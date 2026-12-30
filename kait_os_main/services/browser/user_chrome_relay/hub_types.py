"""Value types of the connector hub: its configuration, the owner's views, results and offer errors.

``hub.ConnectorHub`` owns what they mean; they live here so the hub module holds behaviour only.
Everything here is display-safe: no keys, tickets, nonces or relay tokens.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .endpoint_file import ENDPOINT_HEARTBEAT_INTERVAL_S
from .relay import RelayHandle

OFFER_ERROR_NOT_CONNECTED = "not_connected"
OFFER_ERROR_TRUST_REVOKED = "trust_revoked"
OFFER_ERROR_PAUSED = "paused_by_owner"
OFFER_ERROR_RELOAD_REQUIRED = "extension_reload_required"
OFFER_ERROR_POLICY_DISABLED = "policy_disabled"
OFFER_ERROR_POLICY_UNAVAILABLE = "policy_unavailable"
OFFER_ERROR_BUSY = "busy"
OFFER_ERROR_REFUSED = "session_refused"
OFFER_ERROR_TIMEOUT = "session_start_timeout"

PolicyCheck = Callable[[str], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class HubConfig:
    install_id: str
    #: Every pinned connector extension id (all browsers): the Origin gate. Pairing tickets and
    #: trusts narrow it to exactly one id.
    allowed_extension_ids: Callable[[], frozenset[str]]
    client_name: str = "KAIT"
    #: Where the endpoint file goes (None: no discovery file, e.g. tests).
    endpoint_directory: Path | None = None
    pairing_ttl_s: float = 180.0
    pairing_grace_s: float = 30.0
    max_ticket_failures: int = 5
    max_unauthenticated: int = 8
    first_frame_timeout_s: float = 10.0
    #: Bounds everything before a connection counts: the pairing or reconnect exchange, the welcome
    #: and, for a pairing, the extension's first authenticated frame (proof that the welcome arrived).
    handshake_timeout_s: float = 15.0
    control_idle_timeout_s: float = 60.0
    auth_failure_window_s: float = 600.0
    auth_failure_limit: int = 5
    policy_recheck_s: float = 20.0
    monitor_interval_s: float = 5.0
    max_sessions_per_trust: int = 3
    session_offer_timeout_s: float = 30.0
    session_start_timeout_s: float = 30.0
    revoke_delivery_timeout_s: float = 5.0
    endpoint_heartbeat_s: float = ENDPOINT_HEARTBEAT_INTERVAL_S


@dataclass(frozen=True, slots=True)
class TrustConnectionView:
    trust_id: str
    user_id: str
    browser_family: str
    browser_product: str
    profile_directory: str | None
    #: ``active`` or ``revoke_pending_delivery`` (a tombstone the browser has not confirmed yet).
    status: str
    connected: bool
    paused: bool | None
    reload_required: bool | None
    file_access: bool | None
    host_ok: bool | None
    sessions: int
    created_at: datetime
    last_auth_at: datetime | None
    extension_version: str
    last_seen_s: float | None
    #: When the owner made this browser the default one in Studio (None: never chosen).
    preferred_at: datetime | None = None
    #: The reconnect helper's version as that browser's extension reported it (live only).
    host_version: str | None = None


@dataclass(frozen=True, slots=True)
class RevokeResult:
    revoked: bool
    delivered_to_browser: bool
    sessions_ended: int


@dataclass(frozen=True, slots=True)
class SessionLease:
    session_key: str
    trust_id: str
    browser_family: str
    handle: RelayHandle


__all__ = [
    "OFFER_ERROR_BUSY",
    "OFFER_ERROR_NOT_CONNECTED",
    "OFFER_ERROR_PAUSED",
    "OFFER_ERROR_POLICY_DISABLED",
    "OFFER_ERROR_POLICY_UNAVAILABLE",
    "OFFER_ERROR_REFUSED",
    "OFFER_ERROR_RELOAD_REQUIRED",
    "OFFER_ERROR_TIMEOUT",
    "OFFER_ERROR_TRUST_REVOKED",
    "HubConfig",
    "PolicyCheck",
    "RevokeResult",
    "SessionLease",
    "TrustConnectionView",
]
