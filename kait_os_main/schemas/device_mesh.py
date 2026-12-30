"""Device Mesh schemas.

Owner surfaces:
- device identity
- device pairing/trust
- device capability advertisement
- device task/event envelope
- local inbox/outbox sync carrier

Strict invariant:
- Device Mesh never grants raw remote DB access.
- Devices exchange append-only envelopes and execute capabilities locally.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# One platform vocabulary, owned by the dependency-free contract (Computer Use
# validates its computer bindings against the same enum).
from kait_os_main.contracts.device_platform import DevicePlatform

JSONDict = dict[str, Any]


class DeviceClass(str, Enum):
    DESKTOP = "desktop"
    MOBILE = "mobile"
    TABLET = "tablet"
    WATCH = "watch"
    TV = "tv"
    CONSOLE = "console"
    HOME_HUB = "home_hub"
    APPLIANCE = "appliance"
    OTHER = "other"


class RuntimeProfile(str, Enum):
    MAIN_ANCHOR = "main_anchor"
    EDGE = "edge"
    SATELLITE = "satellite"
    KIOSK = "kiosk"
    APPLIANCE = "appliance"


class TransportType(str, Enum):
    LAN = "lan"
    BLUETOOTH = "bluetooth"
    WEBRTC = "webrtc"
    RELAY = "relay"
    LOCALHOST = "localhost"


class PairingStatus(str, Enum):
    PENDING = "pending"
    PAIRED = "paired"
    REVOKED = "revoked"
    EXPIRED = "expired"
    BLOCKED = "blocked"


class TrustLevel(str, Enum):
    UNVERIFIED = "unverified"
    PROXIMITY_VERIFIED = "proximity_verified"
    OWNER_VERIFIED = "owner_verified"
    OWNER_VERIFIED_PERSISTENT = "owner_verified_persistent"
    RESTRICTED = "restricted"
    BLOCKED = "blocked"


class EnvelopeKind(str, Enum):
    TASK_REQUEST = "task_request"
    TASK_ACK = "task_ack"
    TASK_PROGRESS = "task_progress"
    TASK_RESULT = "task_result"
    EVENT_FACT = "event_fact"
    PRESENCE_UPDATE = "presence_update"
    CAPABILITY_ADVERTISEMENT = "capability_advertisement"
    ASSET_REFERENCE = "asset_reference"
    SYNC_DELTA = "sync_delta"
    ERROR = "error"
    INTERRUPT_REQUEST = "interrupt_request"
    CANCEL_REQUEST = "cancel_request"


class EnvelopePriority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TaskStatus(str, Enum):
    QUEUED = "queued"
    ACCEPTED = "accepted"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class CapabilityAvailability(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    DEGRADED = "degraded"
    PERMISSION_REQUIRED = "permission_required"
    ROLE_REQUIRED = "role_required"


class DeviceIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(..., description="Stable device runtime node id")
    device_label: str = Field(..., description="Mutable human-readable label")
    device_class: DeviceClass
    platform: DevicePlatform
    runtime_profile: RuntimeProfile

    owner_account_id: str
    installation_id: str = Field(..., description="Stable app installation id")
    public_key: str = Field(..., description="Base64 or PEM public key")

    capability_version: int = Field(default=1, ge=1)
    protocol_version: int = Field(default=1, ge=1)

    created_at: datetime
    last_seen_at: datetime | None = None

    metadata: JSONDict = Field(default_factory=dict)


class PairingScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_send_tasks: bool = True
    can_receive_tasks: bool = True
    can_request_capabilities: bool = True
    can_sync_presence: bool = True
    can_transfer_assets: bool = False
    can_request_privileged_capabilities: bool = False


class TransportBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: TransportType
    fallback: list[TransportType] = Field(default_factory=list)


class DevicePairing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pairing_id: str
    initiator_device_id: str
    target_device_id: str
    owner_account_id: str

    status: PairingStatus = PairingStatus.PENDING
    trust_level: TrustLevel = TrustLevel.UNVERIFIED

    transport_binding: TransportBinding
    scope: PairingScope = Field(default_factory=PairingScope)

    created_at: datetime
    confirmed_at: datetime | None = None
    revoked_at: datetime | None = None
    expires_at: datetime | None = None

    metadata: JSONDict = Field(default_factory=dict)


class DeviceCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., examples=["desktop.files.organize", "android.browser.capture_context"])
    version: int = Field(default=1, ge=1)
    availability: CapabilityAvailability = CapabilityAvailability.AVAILABLE

    privileged: bool = False
    requires_confirmation: bool = False

    constraints: JSONDict = Field(default_factory=dict)
    metadata: JSONDict = Field(default_factory=dict)


class CapabilityAdvertisement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    capability_version: int = Field(..., ge=1)
    protocol_version: int = Field(default=1, ge=1)
    capabilities: list[DeviceCapability]
    advertised_at: datetime
    metadata: JSONDict = Field(default_factory=dict)


class DeviceSessionScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_session_id: str | None = None
    world_session_id: str | None = None
    device_session_id: str | None = None


class DeviceCorrelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str | None = None
    parent_envelope_id: str | None = None
    request_id: str | None = None


class DeviceDelegationLinkage(BaseModel):
    """Mirrors KAIT worker/delegation linkage shape."""

    model_config = ConfigDict(extra="forbid")

    parent_execution_id: str | None = None
    parent_tool_call_id: str | None = None
    parent_processor_id: str | None = None


class DeviceAssetReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["asset_reference"] = "asset_reference"
    asset_id: str
    uri: str
    source_device_id: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    metadata: JSONDict = Field(default_factory=dict)


class DeviceTaskExecutionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["sync", "async"] = "async"
    response_mode: Literal["none", "ack", "summary", "full"] = "summary"
    timeout_seconds: int | None = Field(default=60, ge=1)


class DeviceTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    args: JSONDict = Field(default_factory=dict)
    attachments: list[DeviceAssetReference] = Field(default_factory=list)


class DeviceTaskRequestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: DeviceTaskInput = Field(default_factory=DeviceTaskInput)
    execution: DeviceTaskExecutionOptions = Field(default_factory=DeviceTaskExecutionOptions)


class DeviceTaskAckPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    accepted_at: datetime
    remote_execution_id: str | None = None
    queue_position: int | None = Field(default=None, ge=0)
    estimated_start_at: datetime | None = None
    reason: str | None = None


class DeviceTaskProgressPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    remote_execution_id: str
    status: TaskStatus
    progress: JSONDict = Field(default_factory=dict)
    message: str | None = None


class DeviceTaskResultPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    remote_execution_id: str
    status: TaskStatus
    result: JSONDict = Field(default_factory=dict)
    completed_at: datetime | None = None


class DeviceEventFactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_type: str = Field(..., examples=["device.files.changed", "device.runtime.ready"])
    occurred_at: datetime
    payload: JSONDict = Field(default_factory=dict)


class DevicePresencePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    online: bool
    runtime_status: Literal["starting", "ready", "busy", "degraded", "offline"] = "ready"
    battery: JSONDict | None = None
    network: JSONDict | None = None
    observed_at: datetime


class DeviceErrorPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error_code: str
    message: str
    retryable: bool = False
    details: JSONDict = Field(default_factory=dict)


class DeviceTaskEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    envelope_id: str
    kind: EnvelopeKind
    protocol_version: int = Field(default=1, ge=1)

    from_device_id: str
    to_device_id: str | None = None

    session_scope: DeviceSessionScope = Field(default_factory=DeviceSessionScope)
    correlation: DeviceCorrelation = Field(default_factory=DeviceCorrelation)
    delegation: DeviceDelegationLinkage = Field(default_factory=DeviceDelegationLinkage)

    capability: str | None = None
    payload: JSONDict = Field(default_factory=dict)
    constraints: JSONDict = Field(default_factory=dict)

    idempotency_key: str
    created_at: datetime
    expires_at: datetime | None = None

    priority: EnvelopePriority = EnvelopePriority.NORMAL
    requires_ack: bool = True

    metadata: JSONDict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_kind_contract(self) -> DeviceTaskEnvelope:
        if self.kind == EnvelopeKind.TASK_REQUEST and not self.capability:
            raise ValueError("capability is required for task_request")
        return self


class DeviceRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity: DeviceIdentity


class DevicePairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initiator_device_id: str
    target_device_id: str
    method: Literal["qr", "short_code", "proximity", "manual"]
    requested_scope: PairingScope = Field(default_factory=PairingScope)
    metadata: JSONDict = Field(default_factory=dict)


class DevicePairConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pairing_id: str
    confirmation_code: str | None = None
    trust_level: TrustLevel = TrustLevel.OWNER_VERIFIED
    transport_binding: TransportBinding


class DeviceEnvelopeSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    envelope: DeviceTaskEnvelope


class DeviceEnvelopeSubmitResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    envelope_id: str
    status: Literal["queued", "duplicate", "rejected"]
    reason: str | None = None


class DevicePairCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initiator_device_id: str
    target_device_id: str
    transport_binding: TransportBinding
    requested_scope: PairingScope = Field(default_factory=PairingScope)
    metadata: JSONDict = Field(default_factory=dict)


class DevicePairConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trust_level: TrustLevel = TrustLevel.OWNER_VERIFIED
    transport_binding: TransportBinding
    confirmation_code: str | None = None


class DeviceIdentityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    device_label: str
    device_class: str
    platform: str
    runtime_profile: str
    owner_account_id: str
    installation_id: str
    capability_version: int
    protocol_version: int
    created_at: datetime
    last_seen_at: datetime | None = None
    metadata: JSONDict = Field(default_factory=dict)


class DevicePairingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pairing_id: str
    initiator_device_id: str
    target_device_id: str
    owner_account_id: str
    status: str
    trust_level: str
    transport_binding: JSONDict = Field(default_factory=dict)
    scope: JSONDict = Field(default_factory=dict)
    created_at: datetime
    confirmed_at: datetime | None = None
    revoked_at: datetime | None = None
    expires_at: datetime | None = None
    metadata: JSONDict = Field(default_factory=dict)


class DeviceCapabilityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    name: str
    version: int
    availability: str
    privileged: bool
    requires_confirmation: bool
    constraints: JSONDict = Field(default_factory=dict)
    metadata: JSONDict = Field(default_factory=dict)


class DevicePresenceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str
    online: bool
    runtime_status: str
    battery: JSONDict | None = None
    network: JSONDict | None = None
    observed_at: datetime
    last_transport: str | None = None
    metadata: JSONDict = Field(default_factory=dict)


class DeviceEnvelopeQueueResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    envelope_id: str
    idempotency_key: str
    kind: str
    from_device_id: str
    to_device_id: str | None = None
    capability: str | None = None
    status: str
    envelope: JSONDict
