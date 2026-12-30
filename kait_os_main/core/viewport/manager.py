"""
ViewportSessionManager - 뷰포트 세션 생명주기 관리

모든 뷰포트 세션(Browser, Terminal, Code 등)을 중앙에서 관리합니다.
"""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

from kait_os_main.contracts.browser import (
    CANONICAL_VISIBLE_BROWSER_SLOT_TYPE,
    DEFAULT_BROWSER_SESSION_LEASE_TTL_SECONDS,
    BrowserSessionActor,
    BrowserSessionLease,
    BrowserSessionOccupancy,
    build_browser_last_actor,
    canonicalize_visible_browser_slot_type,
    resolve_browser_operation_transport_timeout_seconds,
)

from kait_os_main.contracts.browser.compatibility import build_browser_use_ephemeral_reuse_signature
from kait_os_main.core.config import Config
from kait_os_main.core.runtime.service_ports import (
    build_state_event_scope_key,
    get_arq_pool,
    get_state_event_channel,
)
from kait_os_main.core.viewport.browser_control_subscription import (
    BrowserControlSubscriptionIdentity,
    BrowserControlSubscriptionTracker,
)

from .base import BaseViewportSession, ViewportSessionStatus
from .registry import ViewportSlotRegistry
from .slots.chromium_browser.identity import build_chromium_browser_backend_session_id

logger = logging.getLogger(__name__)
_PUSH_QUEUE_MAX_SIZE = 256
_BROWSER_SESSION_SLOT_TYPES = {CANONICAL_VISIBLE_BROWSER_SLOT_TYPE, "browser_use"}
_DEFAULT_BROWSER_SESSION_TTL_SECONDS = 30 * 60
_DEFAULT_PENDING_BROWSER_SESSION_TTL_SECONDS = 2 * 60
_DEFAULT_BROWSER_TTL_SWEEP_INTERVAL_SECONDS = 30
VIEWPORT_OWNER_API_BASE_URL_ENV = "KAIT_VIEWPORT_OWNER_API_BASE_URL"
VIEWPORT_RUNTIME_INSTANCE_ID_ENV = "KAIT_RUNTIME_INSTANCE_ID"
VIEWPORT_CONTROL_PLANE_API_BASE_URL_ENV = "KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL"
VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID_ENV = "KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID"
VIEWPORT_OWNER_INSTANCE_HEADER = "X-KAIT-Viewport-Owner-Instance-ID"
_VIEWPORT_OWNER_PROCESS_NAME = "backend"
_VIEWPORT_NON_OWNER_PROCESS_PREFIXES = ("graph_worker", "memory_worker")
# Browser-Use owns a bounded 10s graceful kill plus a bounded 5s process-tree
# cleanup.  The manager is the outer lifecycle owner, so its budget must remain
# larger than both inner layers or wait_for() can cancel cleanup mid-flight.
_VIEWPORT_STOP_TIMEOUT_SECONDS = 20.0


class RemoteViewportOwnerRoutingError(RuntimeError):
    """Raised when a viewport request cannot identify its exact owner."""

    error_code = "viewport_owner_routing_unavailable"


@dataclass(frozen=True)
class ViewportOwnerRoutingMetadata:
    """Authenticated, instance-addressable owner route stored with Redis discovery."""

    api_base_url: str
    runtime_instance_id: str


@dataclass
class _ViewportSessionCreationLockEntry:
    """One keyed single-flight lane for viewport creation."""

    lock: asyncio.Lock
    ref_count: int = 0


@dataclass(frozen=True)
class ViewportSessionCreationResult:
    """Owner-issued lifecycle receipt for one viewport create-or-reuse call."""

    session: BaseViewportSession
    created: bool
    creation_disposition: str
    creation_identity_version: int = 1


def _normalize_viewport_owner_api_base_url(value: object) -> str:
    raw_value = str(value).strip() if isinstance(value, str) else ""
    if not raw_value:
        raise RemoteViewportOwnerRoutingError(
            f"Missing {VIEWPORT_OWNER_API_BASE_URL_ENV} owner routing metadata"
        )

    try:
        parsed = urlsplit(raw_value)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise RemoteViewportOwnerRoutingError("Invalid viewport owner API base URL") from exc

    normalized_path = parsed.path.rstrip("/")
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in parsed.netloc)
        or parsed.query
        or parsed.fragment
        or not normalized_path.endswith("/api/v1/viewport")
    ):
        raise RemoteViewportOwnerRoutingError(
            "Viewport owner API base URL must be an http(s) instance endpoint ending in /api/v1/viewport"
        )

    return urlunsplit((parsed.scheme.lower(), parsed.netloc, normalized_path, "", ""))


def _normalize_viewport_runtime_instance_id(value: object) -> str:
    normalized = str(value).strip() if isinstance(value, str) else ""
    if (
        not normalized
        or len(normalized) > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in normalized)
    ):
        raise RemoteViewportOwnerRoutingError(
            f"Missing or invalid {VIEWPORT_RUNTIME_INSTANCE_ID_ENV} owner routing metadata"
        )
    return normalized


def _resolve_viewport_owner_routing_metadata(
    *,
    api_base_url: object,
    runtime_instance_id: object,
) -> ViewportOwnerRoutingMetadata:
    return ViewportOwnerRoutingMetadata(
        api_base_url=_normalize_viewport_owner_api_base_url(api_base_url),
        runtime_instance_id=_normalize_viewport_runtime_instance_id(runtime_instance_id),
    )


def resolve_viewport_owner_routing_metadata(
    *,
    api_base_url: object,
    runtime_instance_id: object,
) -> ViewportOwnerRoutingMetadata:
    """Validate an explicit, instance-addressable viewport owner route."""

    return _resolve_viewport_owner_routing_metadata(
        api_base_url=api_base_url,
        runtime_instance_id=runtime_instance_id,
    )


def _local_personal_viewport_owner_route() -> ViewportOwnerRoutingMetadata | None:
    """Resolve the single-process personal runtime owner without trusting workers.

    The supported personal/Desktop launcher keeps one backend API process on the
    configured ``Config.PORT`` and executes tools in separate ARQ workers.  Those
    workers may target that loopback API owner, but they must never publish
    themselves as viewport owners or accept an exact-owner proxy hop.
    """

    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()
    if process_name and process_name != _VIEWPORT_OWNER_PROCESS_NAME and not any(
        process_name.startswith(prefix) for prefix in _VIEWPORT_NON_OWNER_PROCESS_PREFIXES
    ):
        return None
    if not process_name:
        return None

    host = str(getattr(Config, "HOST", "") or "").strip().lower()
    if host not in {"", "0.0.0.0", "127.0.0.1", "localhost", "::", "::1"}:
        return None
    try:
        port = int(getattr(Config, "PORT", 0))
    except (TypeError, ValueError):
        return None
    if not (1 <= port <= 65535):
        return None

    api_base_url = f"http://127.0.0.1:{port}/api/v1/viewport"
    runtime_instance_id = f"personal-backend:{port}"
    return _resolve_viewport_owner_routing_metadata(
        api_base_url=api_base_url,
        runtime_instance_id=runtime_instance_id,
    )


def resolve_local_viewport_owner_routing_metadata() -> ViewportOwnerRoutingMetadata:
    """Resolve the route this API process may publish and authenticate."""

    api_base_url = os.getenv(VIEWPORT_OWNER_API_BASE_URL_ENV)
    runtime_instance_id = os.getenv(VIEWPORT_RUNTIME_INSTANCE_ID_ENV)
    if api_base_url or runtime_instance_id:
        return _resolve_viewport_owner_routing_metadata(
            api_base_url=api_base_url,
            runtime_instance_id=runtime_instance_id,
        )

    personal_route = _local_personal_viewport_owner_route()
    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()
    if personal_route is not None and process_name == _VIEWPORT_OWNER_PROCESS_NAME:
        return personal_route
    raise RemoteViewportOwnerRoutingError(
        f"Both {VIEWPORT_OWNER_API_BASE_URL_ENV} and {VIEWPORT_RUNTIME_INSTANCE_ID_ENV} are required"
    )


def resolve_viewport_control_plane_routing_metadata() -> ViewportOwnerRoutingMetadata:
    """Resolve the exact API process designated for viewport control-plane requests."""

    api_base_url = os.getenv(VIEWPORT_CONTROL_PLANE_API_BASE_URL_ENV)
    runtime_instance_id = os.getenv(VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID_ENV)
    if api_base_url or runtime_instance_id:
        if not api_base_url or not runtime_instance_id:
            raise RemoteViewportOwnerRoutingError(
                f"Both {VIEWPORT_CONTROL_PLANE_API_BASE_URL_ENV} and "
                f"{VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID_ENV} are required"
            )
        try:
            return _resolve_viewport_owner_routing_metadata(
                api_base_url=api_base_url,
                runtime_instance_id=runtime_instance_id,
            )
        except RemoteViewportOwnerRoutingError as exc:
            raise RemoteViewportOwnerRoutingError(
                "Invalid viewport control-plane owner route"
            ) from exc

    personal_route = _local_personal_viewport_owner_route()
    if personal_route is not None:
        return personal_route
    raise RemoteViewportOwnerRoutingError(
        f"Both {VIEWPORT_CONTROL_PLANE_API_BASE_URL_ENV} and "
        f"{VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID_ENV} are required"
    )


def build_viewport_owner_proxy_headers(
    owner_route: ViewportOwnerRoutingMetadata,
) -> dict[str, str]:
    """Build the authenticated exact-owner headers for an internal proxy hop."""

    return {
        "X-KAIT-Internal-Key": Config.SECRET_KEY,
        "X-KAIT-Viewport-Proxy-Hop": "1",
        VIEWPORT_OWNER_INSTANCE_HEADER: owner_route.runtime_instance_id,
    }


def _build_viewport_redis_session_metadata(session: BaseViewportSession) -> dict[str, object]:
    """Attach exact owner routing to a session snapshot before Redis publication."""

    metadata = session.get_state_snapshot()
    if not isinstance(metadata, dict):
        raise RemoteViewportOwnerRoutingError("Viewport session snapshot must be an object")
    owner_route = resolve_local_viewport_owner_routing_metadata()
    return {
        **metadata,
        "owner_api_base_url": owner_route.api_base_url,
        "owner_runtime_instance_id": owner_route.runtime_instance_id,
    }


def _resolve_positive_int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _browser_session_ttl_seconds(*, pending: bool) -> int:
    if pending:
        return _resolve_positive_int_env(
            "KAIT_PENDING_BROWSER_SESSION_TTL_SECONDS",
            _DEFAULT_PENDING_BROWSER_SESSION_TTL_SECONDS,
        )
    return _resolve_positive_int_env(
        "KAIT_BROWSER_SESSION_TTL_SECONDS",
        _DEFAULT_BROWSER_SESSION_TTL_SECONDS,
    )


def _browser_ttl_sweep_interval_seconds() -> int:
    return _resolve_positive_int_env(
        "KAIT_BROWSER_TTL_SWEEP_INTERVAL_SECONDS",
        _DEFAULT_BROWSER_TTL_SWEEP_INTERVAL_SECONDS,
    )


def _browser_session_lease_ttl_seconds() -> int:
    return _resolve_positive_int_env(
        "KAIT_BROWSER_SESSION_LEASE_TTL_SECONDS",
        DEFAULT_BROWSER_SESSION_LEASE_TTL_SECONDS,
    )


def _canonicalize_slot_type(slot_type: str | None) -> str | None:
    return canonicalize_visible_browser_slot_type(slot_type)


def _slot_type_matches(requested_slot_type: str | None, actual_slot_type: str | None) -> bool:
    if requested_slot_type is None:
        return True
    requested = _canonicalize_slot_type(requested_slot_type) or requested_slot_type
    actual = _canonicalize_slot_type(actual_slot_type) or actual_slot_type
    return requested == actual


def _looks_like_legacy_browser_remote_record(
    *,
    slot_type: str | None,
    config: dict[str, object] | None,
    state: dict[str, object] | None,
    session_id: str | None,
) -> bool:
    normalized_slot_type = str(slot_type or "").strip().lower()
    if normalized_slot_type in {CANONICAL_VISIBLE_BROWSER_SLOT_TYPE, "electron_browser", "electron-browser"}:
        return True
    if normalized_slot_type not in {"", "unknown"}:
        return False

    config_payload = config if isinstance(config, dict) else {}
    state_payload = state if isinstance(state, dict) else {}
    viewport_id = str(config_payload.get("viewport_id") or session_id or "").strip().lower()

    if viewport_id.startswith("browser_") or viewport_id.startswith("browser-"):
        return True
    if any(key in config_payload for key in ("profile_name", "initial_url")):
        return True
    if any(
        key in state_payload
        for key in (
            "current_url",
            "current_title",
            "can_go_back",
            "can_go_forward",
            "is_loading",
            "connected",
        )
    ):
        return True
    return False


def _normalize_remote_slot_type(
    *,
    slot_type: str | None,
    config: dict[str, object] | None,
    state: dict[str, object] | None,
    session_id: str | None,
) -> str | None:
    normalized = str(slot_type or "").strip()
    if normalized and normalized.lower() != "unknown":
        return _canonicalize_slot_type(normalized) or normalized
    if _looks_like_legacy_browser_remote_record(
        slot_type=slot_type,
        config=config,
        state=state,
        session_id=session_id,
    ):
        return CANONICAL_VISIBLE_BROWSER_SLOT_TYPE
    return normalized or None



def _viewport_session_occupancy(session: BaseViewportSession, *, now: datetime | None = None) -> BrowserSessionOccupancy:
    """Manager-owned browser session occupancy/lease projection.

    Keep this as the single place that derives the public occupancy fields from
    viewport session truth.  Runtime adapters, authority and dispatcher may only
    pass through this projection.
    """
    current = now or datetime.now(UTC)
    config = dict(getattr(session, "config", {}) or {})
    lease_ttl_seconds = _browser_session_lease_ttl_seconds()
    actor_id = (
        getattr(session, "operator_ai_id", None)
        or config.get("operator_ai_id")
        or getattr(session, "bound_ai_id", None)
        or config.get("bound_ai_id")
        or config.get("bound_ai_instance_id")
        or getattr(session, "semantic_owner_id", None)
        or config.get("semantic_owner_id")
        or getattr(session, "owner_profile_id", None)
        or config.get("owner_profile_id")
    )
    actor_kind = "ai" if (getattr(session, "bound_ai_id", None) or config.get("bound_ai_id") or config.get("bound_ai_instance_id") or getattr(session, "operator_ai_id", None) or config.get("operator_ai_id")) else "human"
    actor = BrowserSessionActor(kind=actor_kind, actor_id=str(actor_id) if actor_id else None, source="viewport_manager")
    last_actor = build_browser_last_actor(
        actor=actor,
        action_kind=None,
        at=getattr(session, "updated_at", None) or current,
        outcome="succeeded",
    )

    status_value = getattr(getattr(session, "status", None), "value", str(getattr(session, "status", "")))
    lease: BrowserSessionLease | None = None
    if status_value == ViewportSessionStatus.RUNNING.value:
        acquired_at = getattr(session, "updated_at", None) or current
        acquired_at = acquired_at if isinstance(acquired_at, datetime) else current
        lease = BrowserSessionLease(
            lease_id=f"lease:{session.session_id}:{int(acquired_at.timestamp())}",
            holder=actor,
            acquired_at=acquired_at,
            expires_at=acquired_at + timedelta(seconds=lease_ttl_seconds),
        )

    return BrowserSessionOccupancy(
        last_actor=last_actor,
        active_lease=lease,
        updated_at=current,
    )


def build_viewport_session_occupancy_payload(session: BaseViewportSession, *, now: datetime | None = None) -> dict[str, object]:
    return _viewport_session_occupancy(session, now=now).to_dict(now=now)


def serialize_viewport_session_summary(session: BaseViewportSession) -> dict[str, object]:
    """Canonical session summary payload derived from snapshot truth."""
    snapshot = session.get_state_snapshot()
    if not isinstance(snapshot, dict):
        snapshot = {}

    state = snapshot.get("state") if isinstance(snapshot.get("state"), dict) else {}
    config = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else session.config
    status = snapshot.get("status") or getattr(session.status, "value", str(session.status))
    created_at = snapshot.get("created_at") or (session.created_at.isoformat() if getattr(session, "created_at", None) else None)
    updated_at = snapshot.get("updated_at") or (session.updated_at.isoformat() if getattr(session, "updated_at", None) else None)
    user_id = snapshot.get("user_id")
    if user_id is None and getattr(session, "user_id", None) is not None:
        user_id = str(session.user_id)

    owner_profile_id = snapshot.get("owner_profile_id")
    if owner_profile_id is None:
        owner_profile_id = getattr(session, "owner_profile_id", None)

    bound_ai_id = snapshot.get("bound_ai_id")
    if bound_ai_id is None:
        bound_ai_id = getattr(session, "bound_ai_id", None)

    browser_workspace_id = snapshot.get("browser_workspace_id")
    if browser_workspace_id is None:
        browser_workspace_id = getattr(session, "browser_workspace_id", None)

    spatial_mode = snapshot.get("spatial_mode")
    if spatial_mode is None:
        spatial_mode = getattr(session, "spatial_mode", None)

    authority_profile = snapshot.get("authority_profile")
    if authority_profile is None:
        authority_profile = getattr(session, "authority_profile", None)

    authority_owner_kind = snapshot.get("authority_owner_kind")
    if authority_owner_kind is None:
        authority_owner_kind = getattr(session, "authority_owner_kind", None)

    semantic_owner_id = snapshot.get("semantic_owner_id")
    if semantic_owner_id is None:
        semantic_owner_id = getattr(session, "semantic_owner_id", None)

    operator_ai_id = snapshot.get("operator_ai_id")
    if operator_ai_id is None:
        operator_ai_id = getattr(session, "operator_ai_id", None)

    handoff_policy = snapshot.get("handoff_policy")
    if handoff_policy is None:
        handoff_policy = getattr(session, "handoff_policy", None)

    interrupt_policy = snapshot.get("interrupt_policy")
    if interrupt_policy is None:
        interrupt_policy = getattr(session, "interrupt_policy", None)

    return {
        "session_id": session.session_id,
        "slot_type": session.slot_type,
        "status": status,
        "user_id": user_id,
        "owner_profile_id": owner_profile_id,
        "bound_ai_id": bound_ai_id,
        "browser_workspace_id": browser_workspace_id,
        "spatial_mode": spatial_mode,
        "authority_profile": authority_profile,
        "authority_owner_kind": authority_owner_kind,
        "semantic_owner_id": semantic_owner_id,
        "operator_ai_id": operator_ai_id,
        "handoff_policy": handoff_policy,
        "interrupt_policy": interrupt_policy,
        "occupancy": build_viewport_session_occupancy_payload(session),
        "state": state,
        "config": config,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _advertised_owner_instance_id(response: object) -> str | None:
    """Read the owner instance id a 421 response advertises about itself."""

    try:
        payload = response.json()
    except (AttributeError, TypeError, ValueError):
        return None
    detail = payload.get("detail") if isinstance(payload, Mapping) else None
    if not isinstance(detail, Mapping):
        return None
    value = detail.get("owner_runtime_instance_id")
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in normalized)
    ):
        return None
    return normalized


class RemoteViewportSession(BaseViewportSession):
    """
    Proxy for a session managed by another process.
    Delegates all actions to the API of the owner process.
    """

    def __init__(
        self,
        session_id: str,
        slot_type: str,
        config: dict[str, object],
        *,
        owner_api_base_url: object = None,
        owner_runtime_instance_id: object = None,
        **kwargs,
    ):
        if owner_api_base_url is None and owner_runtime_instance_id is None:
            owner_route = None
        else:
            owner_route = _resolve_viewport_owner_routing_metadata(
                api_base_url=owner_api_base_url,
                runtime_instance_id=owner_runtime_instance_id,
            )
        super().__init__(session_id, config, **kwargs)
        self._slot_type = slot_type
        self.owner_api_base_url = owner_route.api_base_url if owner_route else None
        self.owner_runtime_instance_id = owner_route.runtime_instance_id if owner_route else None
        self.api_base_url = self.owner_api_base_url

    def _require_owner_route(self) -> ViewportOwnerRoutingMetadata:
        return _resolve_viewport_owner_routing_metadata(
            api_base_url=self.owner_api_base_url,
            runtime_instance_id=self.owner_runtime_instance_id,
        )

    def _internal_proxy_headers(self) -> dict[str, str]:
        owner_route = self._require_owner_route()
        return build_viewport_owner_proxy_headers(owner_route)

    @staticmethod
    async def _send_owner_request(client: object, method: str, url: str, **kwargs):
        request = getattr(client, "request", None)
        if callable(request):
            return await request(method, url, **kwargs)
        method_handler = getattr(client, method.lower(), None)
        if not callable(method_handler):
            raise AttributeError(f"HTTP client does not support {method}")
        return await method_handler(url, **kwargs)

    async def _request_owner(self, method: str, url: str, **kwargs):
        """Call the exact owner and repair a stale same-endpoint runtime identity once.

        Redis discovery can survive an API hot reload while the loopback owner keeps
        the same address but receives a new runtime instance id. A 421 response is
        therefore actionable routing evidence, not a permanent session failure.
        """
        import httpx

        owner_route = self._require_owner_route()
        async with httpx.AsyncClient(timeout=kwargs.pop("timeout", 10.0), trust_env=False) as client:
            response = await self._send_owner_request(
                client,
                method,
                url,
                headers=build_viewport_owner_proxy_headers(owner_route),
                **kwargs,
            )
            if getattr(response, "status_code", 200) != 421:
                return response

            advertised_instance_id = _advertised_owner_instance_id(response)
            if advertised_instance_id and advertised_instance_id != owner_route.runtime_instance_id:
                advertised_route = _resolve_viewport_owner_routing_metadata(
                    api_base_url=owner_route.api_base_url,
                    runtime_instance_id=advertised_instance_id,
                )
                logger.info(
                    "[RemoteSession] Owner advertised its current instance identity "
                    "(session=%s, old=%s, current=%s)",
                    self.session_id,
                    owner_route.runtime_instance_id,
                    advertised_instance_id,
                )
                self.owner_api_base_url = advertised_route.api_base_url
                self.owner_runtime_instance_id = advertised_route.runtime_instance_id
                self.api_base_url = advertised_route.api_base_url
                return await self._send_owner_request(
                    client,
                    method,
                    url,
                    headers=build_viewport_owner_proxy_headers(advertised_route),
                    **kwargs,
                )

            try:
                current_route = resolve_viewport_control_plane_routing_metadata()
            except RemoteViewportOwnerRoutingError:
                return response
            if current_route.api_base_url != owner_route.api_base_url:
                return response

            logger.info(
                "[RemoteSession] Refreshing stale viewport owner instance identity "
                "(session=%s, old=%s, current=%s)",
                self.session_id,
                owner_route.runtime_instance_id,
                current_route.runtime_instance_id,
            )
            self.owner_api_base_url = current_route.api_base_url
            self.owner_runtime_instance_id = current_route.runtime_instance_id
            self.api_base_url = current_route.api_base_url
            suffix = ""
            for candidate in ("/browser-operation", "/action"):
                if url.endswith(candidate):
                    suffix = candidate
                    break
            retry_url = f"{current_route.api_base_url}/sessions/{self.session_id}{suffix}"
            return await self._send_owner_request(
                client,
                method,
                retry_url,
                headers=build_viewport_owner_proxy_headers(current_route),
                **kwargs,
            )

    @property
    def slot_type(self) -> str:
        return self._slot_type

    async def start(self):
        pass

    async def stop(self):
        pass

    def apply_remote_summary(self, summary: dict[str, object]) -> None:
        if not isinstance(summary, dict):
            return

        status_value = summary.get("status")
        if isinstance(status_value, str):
            try:
                self.status = ViewportSessionStatus(status_value)
            except ValueError:
                pass

        state_value = summary.get("state")
        if isinstance(state_value, dict):
            self.state = dict(state_value)

        config_value = summary.get("config")
        if isinstance(config_value, dict):
            self.config = dict(config_value)

        owner_profile_value = summary.get("owner_profile_id") or summary.get("owner_id")
        if isinstance(owner_profile_value, str):
            normalized_owner = owner_profile_value.strip()
            self.owner_profile_id = normalized_owner or None

        bound_ai_value = summary.get("bound_ai_id")
        if isinstance(bound_ai_value, str):
            normalized_bound_ai = bound_ai_value.strip()
            self.bound_ai_id = normalized_bound_ai or None

        browser_workspace_value = summary.get("browser_workspace_id")
        if browser_workspace_value is None and isinstance(self.config, dict):
            browser_workspace_value = self.config.get("browser_workspace_id")
        if isinstance(browser_workspace_value, str):
            normalized_workspace = browser_workspace_value.strip()
            self.browser_workspace_id = normalized_workspace or None
            if self.browser_workspace_id is not None:
                self.config["browser_workspace_id"] = self.browser_workspace_id

        spatial_mode_value = summary.get("spatial_mode")
        self.spatial_mode = spatial_mode_value.strip() if isinstance(spatial_mode_value, str) and spatial_mode_value.strip() else None
        authority_profile_value = summary.get("authority_profile")
        self.authority_profile = authority_profile_value.strip() if isinstance(authority_profile_value, str) and authority_profile_value.strip() else None
        authority_owner_kind_value = summary.get("authority_owner_kind")
        self.authority_owner_kind = authority_owner_kind_value.strip() if isinstance(authority_owner_kind_value, str) and authority_owner_kind_value.strip() else None
        semantic_owner_id_value = summary.get("semantic_owner_id")
        self.semantic_owner_id = semantic_owner_id_value.strip() if isinstance(semantic_owner_id_value, str) and semantic_owner_id_value.strip() else None
        operator_ai_id_value = summary.get("operator_ai_id")
        self.operator_ai_id = operator_ai_id_value.strip() if isinstance(operator_ai_id_value, str) and operator_ai_id_value.strip() else None
        handoff_policy_value = summary.get("handoff_policy")
        self.handoff_policy = handoff_policy_value.strip() if isinstance(handoff_policy_value, str) and handoff_policy_value.strip() else None
        interrupt_policy_value = summary.get("interrupt_policy")
        self.interrupt_policy = interrupt_policy_value.strip() if isinstance(interrupt_policy_value, str) and interrupt_policy_value.strip() else None

        created_at_value = summary.get("created_at")
        if isinstance(created_at_value, str):
            try:
                self.created_at = datetime.fromisoformat(created_at_value)
            except ValueError:
                pass

        updated_at_value = summary.get("updated_at")
        if isinstance(updated_at_value, str):
            try:
                self.updated_at = datetime.fromisoformat(updated_at_value)
            except ValueError:
                pass

    async def refresh_from_api(
        self,
        *,
        user_id: str | None,
        owner_profile_id: str | None,
        bound_ai_id: str | None = None,
    ) -> None:
        if not user_id:
            return

        params: dict[str, object] = {"user_id": str(user_id)}
        effective_owner_profile_id = owner_profile_id or self.owner_profile_id
        effective_bound_ai_id = bound_ai_id or self.bound_ai_id
        if effective_owner_profile_id:
            params["owner_profile_id"] = effective_owner_profile_id
        if effective_bound_ai_id:
            params["bound_ai_id"] = effective_bound_ai_id

        owner_route = self._require_owner_route()
        url = f"{owner_route.api_base_url}/sessions/{self.session_id}"
        response = await self._request_owner("GET", url, params=params, timeout=10.0)
        response.raise_for_status()
        self.apply_remote_summary(response.json())

    async def close_remote(
        self,
        *,
        user_id: str | None,
        owner_profile_id: str | None = None,
        bound_ai_id: str | None = None,
    ) -> bool:
        if not user_id:
            return False


        owner_route = self._require_owner_route()
        url = f"{owner_route.api_base_url}/sessions/{self.session_id}"
        params: dict[str, str] = {"user_id": str(user_id)}
        effective_owner_profile_id = owner_profile_id or self.owner_profile_id
        effective_bound_ai_id = bound_ai_id or self.bound_ai_id
        if effective_owner_profile_id:
            params["owner_profile_id"] = str(effective_owner_profile_id)
        if effective_bound_ai_id:
            params["bound_ai_id"] = str(effective_bound_ai_id)
        response = await self._request_owner("DELETE", url, params=params, timeout=10.0)
        response.raise_for_status()
        return True

    async def execute_browser_operation(
        self,
        operation: str,
        payload: dict[str, object],
        *,
        policy: dict[str, object] | None = None,
        operator_ai_id: str | None = None,
    ) -> dict[str, object]:
        """Delegate one high-level BrowserAuthority operation to the exact owner."""
        owner_route = self._require_owner_route()
        url = f"{owner_route.api_base_url}/sessions/{self.session_id}/browser-operation"
        params_get: dict[str, object] | None = {"user_id": str(self.user_id)} if self.user_id else None
        if params_get is not None:
            if self.owner_profile_id:
                params_get["owner_profile_id"] = self.owner_profile_id
            if self.bound_ai_id:
                params_get["bound_ai_id"] = self.bound_ai_id
        request_payload: dict[str, object] = {
            "operation": operation,
            "payload": dict(payload),
            "policy": dict(policy or {}),
        }
        normalized_operator_ai_id = str(operator_ai_id).strip() if operator_ai_id else None
        if normalized_operator_ai_id:
            request_payload["operator_ai_id"] = normalized_operator_ai_id
        response = await self._request_owner(
            "POST",
            url,
            json=request_payload,
            params=params_get,
            timeout=resolve_browser_operation_transport_timeout_seconds(operation, payload),
        )
        try:
            result = response.json()
        except (TypeError, ValueError):
            result = None
        status_code = int(getattr(response, "status_code", 200) or 200)
        if isinstance(result, dict):
            if status_code >= 400 and "success" not in result:
                detail = result.get("detail")
                detail_payload = dict(detail) if isinstance(detail, dict) else {}
                message = (
                    detail
                    if isinstance(detail, str)
                    else detail_payload.get("message")
                    or detail_payload.get("error")
                    or f"Viewport owner browser operation failed with HTTP {status_code}"
                )
                error_code = detail_payload.get("error_code") or "viewport_owner_browser_operation_failed"
                failure = {
                    "success": False,
                    "operation": operation,
                    "error": str(message),
                    "error_code": str(error_code),
                    "status_code": status_code,
                }
                if detail_payload:
                    failure["detail"] = detail_payload
                return failure
            if status_code < 400:
                response.raise_for_status()
            return dict(result)
        if status_code >= 400:
            response_text = str(getattr(response, "text", "") or "").strip()
            return {
                "success": False,
                "operation": operation,
                "error": response_text or f"Viewport owner browser operation failed with HTTP {status_code}",
                "error_code": "viewport_owner_browser_operation_failed",
                "status_code": status_code,
            }
        response.raise_for_status()
        return {
            "success": False,
            "operation": operation,
            "error": "Invalid browser operation response",
            "error_code": "viewport_owner_browser_operation_invalid_response",
            "status_code": status_code,
        }

    async def handle_action(self, action: str, params: dict[str, object]) -> dict[str, object]:
        """Delegate action to the API"""

        owner_route = self._require_owner_route()
        url = f"{owner_route.api_base_url}/sessions/{self.session_id}/action"
        payload = {"action": action, "params": params}
        params_get: dict[str, object] | None = {"user_id": str(self.user_id)} if self.user_id else None
        if params_get is not None:
            if self.owner_profile_id:
                params_get["owner_profile_id"] = self.owner_profile_id
            if self.bound_ai_id:
                params_get["bound_ai_id"] = self.bound_ai_id

        try:
            resp = await self._request_owner(
                "POST",
                url,
                json=payload,
                params=params_get,
                timeout=30.0,
            )
            resp.raise_for_status()
            result = resp.json()
            return result.get("result", result)
        except Exception as e:
            logger.error(f"[RemoteSession] Action failed: {e}")
            return {"success": False, "error": str(e)}

    async def stream_updates(self) -> AsyncIterator[dict[str, object]]:
        yield {"type": "error", "message": "Streaming not supported via proxy (use direct API connection)"}


class ViewportSessionManager:
    """
    뷰포트 세션 생명주기 관리.
    """

    def __init__(self, registry: ViewportSlotRegistry | None = None):
        """
        Manager 초기화.
        """
        self.registry = registry or ViewportSlotRegistry.get_instance()
        self.sessions: dict[str, BaseViewportSession] = {}
        self._user_sessions: dict[str, list[str]] = {}  # user_id(str) -> [session_ids]
        self._scoped_sessions: dict[str, list[str]] = {}  # (user_id, owner_profile_id) -> [session_ids]
        self._session_push_queues: dict[str, asyncio.Queue] = {}  # session_id -> pushed updates
        self._last_browser_ttl_sweep_at: datetime | None = None
        self._browser_ttl_sweeper_task: asyncio.Task[None] | None = None
        self._creation_lock_table_guard = asyncio.Lock()
        self._creation_locks: dict[str, _ViewportSessionCreationLockEntry] = {}
        # Owns the session-level browser control subscription lifecycle (open/close),
        # announced over the same session event stream as per-action presence.
        self._browser_control_subscription = BrowserControlSubscriptionTracker(
            push_events=self.push_session_events,
            ttl_seconds=_browser_session_lease_ttl_seconds(),
        )

    def _normalize_user_id(self, user_id: str | UUID | None) -> str | None:
        """user_id를 문자열로 정규화"""
        if user_id is None:
            return None
        return str(user_id)

    @staticmethod
    def _normalize_creation_identity(value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    def _build_session_creation_lock_key(
        self,
        *,
        slot_type: str,
        config: dict | None,
        session_id: str | None,
        user_id: str | UUID | None,
    ) -> str:
        """Return the smallest creation lane that must be serialized.

        Explicit IDs and singleton scopes are idempotency lanes. Implicit
        ephemeral Browser-Use sessions share a lane only when the exact stable
        browser workspace and launch-compatibility signature match. Every other
        creation receives an independent lane so unrelated viewport startups can
        proceed in parallel.
        """

        normalized_slot_type = _canonicalize_slot_type(slot_type) or slot_type
        user_id_str = self._normalize_user_id(user_id)
        config_payload = dict(config or {})
        owner_profile_id = self._normalize_owner_profile_id(
            config_payload.get("owner_profile_id"),
            fallback_user_id=user_id_str,
        )
        bound_ai_id = self._normalize_creation_identity(
            config_payload.get("bound_ai_id") or config_payload.get("bound_ai_instance_id")
        )
        normalized_session_id = self._normalize_creation_identity(session_id)
        if normalized_session_id is not None:
            return json.dumps(
                (
                    "explicit",
                    normalized_slot_type,
                    normalized_session_id,
                    user_id_str,
                    owner_profile_id,
                    bound_ai_id,
                ),
                separators=(",", ":"),
            )

        manifest = self.registry.get_manifest(normalized_slot_type) or {}
        if self.registry.is_singleton(normalized_slot_type):
            return json.dumps(
                ("singleton", normalized_slot_type, user_id_str, owner_profile_id),
                separators=(",", ":"),
            )

        if normalized_slot_type == "browser_use":
            merged_config = {**self._get_default_config(manifest), **config_payload}
            browser_workspace_id = self._normalize_creation_identity(
                merged_config.get("browser_workspace_id")
            )
            reuse_signature = build_browser_use_ephemeral_reuse_signature(merged_config)
            if browser_workspace_id is not None and reuse_signature is not None:
                return json.dumps(
                    (
                        "browser_use_ephemeral",
                        user_id_str,
                        owner_profile_id,
                        bound_ai_id,
                        browser_workspace_id,
                        reuse_signature,
                    ),
                    separators=(",", ":"),
                )

        return f"independent:{uuid4()}"

    @asynccontextmanager
    async def _acquire_session_creation_lock(self, key: str) -> AsyncIterator[None]:
        """Serialize one creation identity without blocking unrelated startups."""

        async with self._creation_lock_table_guard:
            entry = self._creation_locks.get(key)
            if entry is None:
                entry = _ViewportSessionCreationLockEntry(lock=asyncio.Lock())
                self._creation_locks[key] = entry
            entry.ref_count += 1

        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                entry.lock.release()
            async with self._creation_lock_table_guard:
                entry.ref_count -= 1
                if entry.ref_count == 0 and self._creation_locks.get(key) is entry:
                    self._creation_locks.pop(key, None)

    def _normalize_owner_profile_id(
        self,
        owner_profile_id: str | UUID | None,
        fallback_user_id: str | UUID | None = None,
    ) -> str | None:
        if isinstance(owner_profile_id, UUID):
            return str(owner_profile_id)
        if isinstance(owner_profile_id, str):
            normalized = owner_profile_id.strip()
            if normalized:
                return normalized
        return self._normalize_user_id(fallback_user_id)

    @staticmethod
    def _session_owner_matches(
        session: BaseViewportSession,
        owner_profile_id: str | None,
        *,
        allow_same_user_session_sharing: bool = False,
    ) -> bool:
        if owner_profile_id is None:
            return True
        if allow_same_user_session_sharing and ViewportSessionManager._session_is_visible_browser_runtime(session):
            return True
        session_owner = str(session.owner_profile_id).strip() if session.owner_profile_id else ""
        return bool(session_owner and session_owner == owner_profile_id)

    @staticmethod
    def _session_bound_ai_matches(
        session: BaseViewportSession,
        bound_ai_id: str | None,
        *,
        allow_same_user_session_sharing: bool = False,
    ) -> bool:
        if bound_ai_id is None:
            return True
        # Chromium-attached sessions represent one physical visible browser
        # surface. `bound_ai_id` is operator/authority metadata that can change
        # as the user switches AI context, but only when the request's connector
        # policy explicitly permits same-user visible-session sharing.
        if allow_same_user_session_sharing and ViewportSessionManager._session_is_visible_browser_runtime(session):
            return True
        session_bound_ai = str(session.bound_ai_id).strip() if session.bound_ai_id else ""
        return bool(session_bound_ai and session_bound_ai == bound_ai_id)

    def _build_session_scope_key(
        self,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
    ) -> str | None:
        return build_state_event_scope_key(
            user_id=self._normalize_user_id(user_id),
            owner_profile_id=self._normalize_owner_profile_id(owner_profile_id),
        )

    def _build_visible_browser_fallback_scope_keys(
        self,
        *,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
    ) -> list[str]:
        """Return same-user fallback scopes for the one shared visible browser surface.

        Detached/browser_use sessions remain owner-scoped. The fallback exists only
        so a worker can discover Chromium registered by the user's Studio process
        under the user profile rather than the currently executing AI profile.
        """
        user_id_str = self._normalize_user_id(user_id)
        if not user_id_str:
            return []
        requested_scope_key = self._build_session_scope_key(
            user_id=user_id_str,
            owner_profile_id=owner_profile_id,
        )
        fallback_scope_key = self._build_session_scope_key(
            user_id=user_id_str,
            owner_profile_id=user_id_str,
        )
        if not fallback_scope_key or fallback_scope_key == requested_scope_key:
            return []
        return [fallback_scope_key]

    def _register_session_scope(
        self,
        *,
        session_id: str,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
    ) -> None:
        scope_key = self._build_session_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return
        scoped_list = self._scoped_sessions.setdefault(scope_key, [])
        if session_id not in scoped_list:
            scoped_list.append(session_id)

    def _unregister_session_scope(
        self,
        *,
        session_id: str,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
    ) -> None:
        scope_key = self._build_session_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return
        scoped_list = self._scoped_sessions.get(scope_key)
        if not scoped_list:
            return
        if session_id in scoped_list:
            scoped_list.remove(session_id)
        if not scoped_list:
            self._scoped_sessions.pop(scope_key, None)

    async def _publish_viewport_event(
        self,
        *,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
        event: dict[str, object],
        mirror_to_user_scope: bool = False,
    ) -> None:
        """
        Publish viewport lifecycle events with owner scope.

        - owner == user fallback: publish user-wide (legacy)
        - owner explicit and different: publish owner-scoped only
        """
        user_id_str = self._normalize_user_id(user_id)
        if not user_id_str:
            return
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id, fallback_user_id=user_id_str)
        channel = get_state_event_channel()
        if not owner_profile_str or owner_profile_str == user_id_str:
            await channel.publish(user_id_str, event)
            return
        await channel.publish_scoped(
            user_id=user_id_str,
            owner_profile_id=owner_profile_str,
            event=event,
        )
        if mirror_to_user_scope:
            await channel.publish(user_id_str, event)

    async def publish_owner_event(
        self,
        *,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
        event: dict[str, object],
    ) -> None:
        """Publish an owner-scoped event raised by a session before it is registered (e.g. while it pairs)."""
        await self._publish_viewport_event(user_id=user_id, owner_profile_id=owner_profile_id, event=event)

    def _get_or_create_push_queue(self, session_id: str) -> asyncio.Queue:
        queue = self._session_push_queues.get(session_id)
        if queue is None:
            queue = asyncio.Queue(maxsize=_PUSH_QUEUE_MAX_SIZE)
            self._session_push_queues[session_id] = queue
        return queue

    @staticmethod
    def _replace_coalesced_event(queue: asyncio.Queue, event: dict[str, object]) -> bool:
        """Swap an already-queued event that shares this event's ``coalesce_key``.

        Only the newest of a latest-wins stream is worth delivering. Replacing in place keeps
        the queue's order stable, so a frame never jumps ahead of unrelated events.
        """

        key = event.get("coalesce_key")
        if not key:
            return False
        pending = getattr(queue, "_queue", None)
        if pending is None:
            return False
        for index, queued in enumerate(pending):
            if isinstance(queued, dict) and queued.get("coalesce_key") == key:
                pending[index] = event
                return True
        return False

    async def push_session_events(
        self,
        *,
        session_id: str | UUID,
        events: list[dict[str, object]],
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
    ) -> int:
        """Push events into one concrete, guarded viewport/browser session stream."""
        if not events:
            return 0
        session_id_str = str(session_id)
        session = await self.get_session(
            session_id_str,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            resolve_remote=False,
        )
        if session is None:
            return 0

        queue = self._get_or_create_push_queue(session_id_str)
        delivered = 0
        for event_payload in events:
            if not isinstance(event_payload, dict):
                continue
            # A latest-wins event (a live screen frame) replaces the one still waiting
            # instead of queueing behind it. Without this, a phone that was away for a
            # while replays a backlog of stale screens when it returns.
            if self._replace_coalesced_event(queue, event_payload):
                delivered += 1
                continue
            try:
                queue.put_nowait(event_payload)
                delivered += 1
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(event_payload)
                    delivered += 1
                except Exception:
                    logger.debug("[Manager] Dropped pushed session event for session=%s (queue full)", session_id_str)
            except Exception as exc:
                logger.debug("[Manager] Failed to push session event(session=%s): %s", session_id_str, exc)
        return delivered

    @staticmethod
    def _session_is_browser_runtime(session: BaseViewportSession) -> bool:
        slot_type = _canonicalize_slot_type(getattr(session, "slot_type", None)) or getattr(session, "slot_type", None)
        return slot_type in _BROWSER_SESSION_SLOT_TYPES

    @staticmethod
    def _session_is_visible_browser_runtime(session: BaseViewportSession) -> bool:
        slot_type = _canonicalize_slot_type(getattr(session, "slot_type", None)) or getattr(session, "slot_type", None)
        return slot_type == CANONICAL_VISIBLE_BROWSER_SLOT_TYPE

    @staticmethod
    def _session_activity_time(session: BaseViewportSession) -> datetime:
        value = getattr(session, "updated_at", None) or getattr(session, "created_at", None)
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return datetime.now(UTC)

    @staticmethod
    def _session_is_pending_or_disconnected(session: BaseViewportSession) -> bool:
        status = getattr(session, "status", None)
        if status == ViewportSessionStatus.PENDING:
            return True
        state = getattr(session, "state", None)
        if isinstance(state, dict) and state.get("connected") is False:
            return True
        return False

    def _expired_browser_session_ids(self, *, now: datetime) -> list[str]:
        expired: list[str] = []
        for session in list(self.sessions.values()):
            # The visible Chromium surface is user-owned and must not disappear
            # merely because AI control was idle. Detached Browser-Use runtimes are
            # manager-owned and therefore eligible for automatic TTL cleanup.
            if not self._session_is_browser_runtime(session) or self._session_is_visible_browser_runtime(session):
                continue
            ttl_seconds = _browser_session_ttl_seconds(
                pending=self._session_is_pending_or_disconnected(session),
            )
            if now - self._session_activity_time(session) < timedelta(seconds=ttl_seconds):
                continue
            expired.append(session.session_id)
        return expired

    async def _browser_ttl_sweeper_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(_browser_ttl_sweep_interval_seconds())
                await self.prune_expired_browser_sessions(force=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[Manager] Browser TTL sweep failed; cleanup loop will continue")

    def start_browser_ttl_sweeper(self) -> bool:
        """Start the owner-local detached-browser cleanup loop once."""

        task = self._browser_ttl_sweeper_task
        if task is not None and not task.done():
            return False
        self._browser_ttl_sweeper_task = asyncio.create_task(
            self._browser_ttl_sweeper_loop(),
            name="viewport-browser-ttl-sweeper",
        )
        return True

    async def stop_browser_ttl_sweeper(self) -> None:
        task = self._browser_ttl_sweeper_task
        self._browser_ttl_sweeper_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def close_all_browser_sessions(self, *, reason: str = "manager_shutdown") -> int:
        """Close all manager-owned detached browser runtimes; preserve visible user Chromium."""

        session_ids = [
            session.session_id
            for session in list(self.sessions.values())
            if self._session_is_browser_runtime(session) and not self._session_is_visible_browser_runtime(session)
        ]
        async def _close_detached_session(session_id: str) -> bool:
            session = self.sessions.get(session_id)
            if session is None:
                return False
            try:
                return bool(
                    await self.close_session(
                        session_id,
                        user_id=session.user_id,
                        resolve_remote=False,
                        reason=reason,
                    )
                )
            except Exception:
                logger.warning("[Manager] Browser shutdown cleanup failed(session=%s)", session_id, exc_info=True)
                return False

        closed = await asyncio.gather(*(_close_detached_session(session_id) for session_id in session_ids))
        return sum(1 for was_closed in closed if was_closed)

    async def shutdown(self) -> int:
        """Stop cleanup ownership and release all detached browser runtimes."""

        await self.stop_browser_ttl_sweeper()
        return await self.close_all_browser_sessions(reason="backend_shutdown")

    async def prune_expired_browser_sessions(self, *, force: bool = False) -> int:
        """Close browser viewport sessions that exceeded inactivity TTL."""
        now = datetime.now(UTC)
        if not force and self._last_browser_ttl_sweep_at is not None:
            elapsed = now - self._last_browser_ttl_sweep_at
            if elapsed < timedelta(seconds=_browser_ttl_sweep_interval_seconds()):
                return 0
        self._last_browser_ttl_sweep_at = now
        expired_session_ids = self._expired_browser_session_ids(now=now)
        if not expired_session_ids:
            return 0

        closed_count = 0
        for session_id in expired_session_ids:
            session = self.sessions.get(session_id)
            if session is None:
                continue
            try:
                closed = await self.close_session(
                    session_id,
                    user_id=session.user_id,
                    resolve_remote=False,
                    reason="ttl_expired",
                )
            except Exception:
                logger.warning("[Manager] Browser TTL cleanup failed(session=%s)", session_id, exc_info=True)
                continue
            if closed:
                closed_count += 1
        if closed_count:
            logger.info("[Manager] Browser TTL cleanup closed %s expired session(s)", closed_count)
        return closed_count

    @staticmethod
    def _decode_remote_session_id(raw_session_id: object) -> str | None:
        session_id = raw_session_id.decode() if isinstance(raw_session_id, bytes) else str(raw_session_id)
        normalized = session_id.strip()
        return normalized or None

    @staticmethod
    def _decode_remote_session_summary(raw_payload: object) -> dict[str, object] | None:
        if raw_payload is None:
            return None
        if isinstance(raw_payload, bytes):
            try:
                raw_payload = raw_payload.decode()
            except UnicodeDecodeError:
                return None
        if isinstance(raw_payload, str):
            try:
                raw_payload = json.loads(raw_payload)
            except (TypeError, ValueError):
                return None
        if isinstance(raw_payload, dict):
            return dict(raw_payload)
        return None

    @staticmethod
    def _remote_session_from_summary(
        *,
        session_id: str,
        summary: dict[str, object],
        slot_type: str,
    ) -> RemoteViewportSession:
        config = summary.get("config") if isinstance(summary.get("config"), dict) else {}
        owner_route = _resolve_viewport_owner_routing_metadata(
            api_base_url=summary.get("owner_api_base_url"),
            runtime_instance_id=summary.get("owner_runtime_instance_id"),
        )
        return RemoteViewportSession(
            session_id=session_id,
            slot_type=slot_type,
            config=dict(config),
            user_id=summary.get("user_id"),
            owner_profile_id=summary.get("owner_profile_id"),
            bound_ai_id=summary.get("bound_ai_id"),
            owner_api_base_url=owner_route.api_base_url,
            browser_workspace_id=summary.get("browser_workspace_id"),
            owner_runtime_instance_id=owner_route.runtime_instance_id,
        )

    @staticmethod
    def _repair_same_endpoint_owner_route_summary(
        summary: dict[str, object] | None,
    ) -> dict[str, object] | None:
        """Refresh only a stale instance id for the currently configured endpoint."""
        if summary is None:
            return None
        repaired = dict(summary)
        try:
            published_route = _resolve_viewport_owner_routing_metadata(
                api_base_url=repaired.get("owner_api_base_url"),
                runtime_instance_id=repaired.get("owner_runtime_instance_id"),
            )
            current_route = resolve_viewport_control_plane_routing_metadata()
        except RemoteViewportOwnerRoutingError:
            return repaired
        if (
            published_route.api_base_url == current_route.api_base_url
            and published_route.runtime_instance_id != current_route.runtime_instance_id
        ):
            repaired["owner_runtime_instance_id"] = current_route.runtime_instance_id
        return repaired

    async def _load_remote_session_summaries(
        self,
        redis: object,
        session_ids: list[str],
    ) -> dict[str, dict[str, object]]:
        normalized_session_ids = [session_id for session_id in session_ids if session_id]
        if not normalized_session_ids:
            return {}

        hmget = getattr(redis, "hmget", None)
        if callable(hmget):
            try:
                raw_payloads = await hmget("kait:viewport:sessions", normalized_session_ids)
            except TypeError:
                raw_payloads = await hmget("kait:viewport:sessions", *normalized_session_ids)
            return {
                session_id: meta
                for session_id, raw_payload in zip(normalized_session_ids, raw_payloads or [], strict=False)
                if (meta := self._decode_remote_session_summary(raw_payload)) is not None
            }

        summaries: dict[str, dict[str, object]] = {}
        for session_id in normalized_session_ids:
            raw_payload = await redis.hget("kait:viewport:sessions", session_id)
            meta = self._decode_remote_session_summary(raw_payload)
            if meta is not None:
                summaries[session_id] = meta
        return summaries

    @staticmethod
    def _is_remote_lookup_not_found(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        return status_code == 404

    async def _remove_remote_session_records(
        self,
        *,
        session_id: str,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
    ) -> None:
        redis = await get_arq_pool()
        if not redis:
            return

        await redis.hdel("kait:viewport:sessions", session_id)
        scope_key = self._build_session_scope_key(
            user_id=user_id,
            owner_profile_id=owner_profile_id,
        )
        if scope_key:
            await redis.srem(f"kait:viewport:scope:{scope_key}", session_id)

    async def _refresh_remote_sessions(
        self,
        sessions: list[RemoteViewportSession],
        *,
        user_id: str | None,
        owner_profile_id: str | None,
    ) -> list[RemoteViewportSession]:
        refreshed_sessions: list[RemoteViewportSession] = []

        async def _refresh(session: RemoteViewportSession) -> RemoteViewportSession | None:
            try:
                await session.refresh_from_api(
                    user_id=user_id,
                    owner_profile_id=owner_profile_id,
                    bound_ai_id=session.bound_ai_id,
                )
                return session
            except Exception as exc:
                if self._is_remote_lookup_not_found(exc):
                    try:
                        await self._remove_remote_session_records(
                            session_id=session.session_id,
                            user_id=session.user_id,
                            owner_profile_id=session.owner_profile_id,
                        )
                        logger.info(f"[Manager] Pruned stale remote session discovery(session={session.session_id})")
                    except Exception as cleanup_exc:
                        logger.warning(
                            f"[Manager] Failed to prune stale remote session(session={session.session_id}): {cleanup_exc}"
                        )
                    return None
                logger.debug(f"[Manager] Remote session list refresh failed(session={session.session_id}): {exc}")
                return session

        results = await asyncio.gather(*(_refresh(session) for session in sessions))
        for session in results:
            if session is not None:
                refreshed_sessions.append(session)
        return refreshed_sessions

    async def create_session_with_receipt(
        self,
        slot_type: str,
        config: dict | None = None,
        session_id: str | None = None,
        user_id: str | UUID | None = None,
    ) -> ViewportSessionCreationResult:
        """
        새 뷰포트 세션 생성 (동일 생성 identity만 single-flight 직렬화).
        """
        await self.prune_expired_browser_sessions()

        creation_lock_key = self._build_session_creation_lock_key(
            slot_type=slot_type,
            config=config,
            session_id=session_id,
            user_id=user_id,
        )
        async with self._acquire_session_creation_lock(creation_lock_key):
            slot_type = _canonicalize_slot_type(slot_type) or slot_type
            user_id_str = self._normalize_user_id(user_id)
            config_payload = config or {}
            owner_profile_id = self._normalize_owner_profile_id(
                config_payload.get("owner_profile_id"),
                fallback_user_id=user_id_str,
            )
            bound_ai_id_raw = config_payload.get("bound_ai_id") or config_payload.get("bound_ai_instance_id")
            bound_ai_id = str(bound_ai_id_raw).strip() if bound_ai_id_raw is not None else None
            if bound_ai_id == "":
                bound_ai_id = None

            manifest = self.registry.get_manifest(slot_type)
            if not manifest:
                raise ValueError(f"Unknown slot type: {slot_type}")

            # 싱글톤 체크 (해당 singleton scope의 creation lane 안에서 확인)
            if self.registry.is_singleton(slot_type):
                existing = await self.get_session_by_type(
                    slot_type,
                    user_id=user_id_str,
                    owner_profile_id=owner_profile_id,
                )
                if existing:
                    logger.info(f"Returning existing singleton session: {existing.session_id}")
                    return ViewportSessionCreationResult(
                        session=existing,
                        created=False,
                        creation_disposition="reused",
                    )

            # 세션 클래스 가져오기
            session_class = self.registry.get_session_class(slot_type)
            if not session_class:
                raise ValueError(f"Session class not found for slot type: {slot_type}")

            # 설정 병합
            default_config = self._get_default_config(manifest)
            merged_config = {**default_config, **config_payload}

            if session_id is None and slot_type == "browser_use":
                browser_workspace_id = self._normalize_creation_identity(
                    merged_config.get("browser_workspace_id")
                )
                if browser_workspace_id is not None:
                    merged_config["browser_workspace_id"] = browser_workspace_id
                reuse_signature = build_browser_use_ephemeral_reuse_signature(merged_config)
                if browser_workspace_id is not None and reuse_signature is not None:
                    for existing in self.sessions.values():
                        existing_user_id = self._normalize_user_id(getattr(existing, "user_id", None))
                        existing_owner_profile_id = self._normalize_owner_profile_id(
                            getattr(existing, "owner_profile_id", None),
                            fallback_user_id=existing_user_id,
                        )
                        existing_bound_ai_id = self._normalize_creation_identity(
                            getattr(existing, "bound_ai_id", None)
                        )
                        existing_config = getattr(existing, "config", None)
                        existing_workspace_id = self._normalize_creation_identity(
                            getattr(existing, "browser_workspace_id", None)
                            or (
                                existing_config.get("browser_workspace_id")
                                if isinstance(existing_config, dict)
                                else None
                            )
                        )
                        if (
                            getattr(existing, "slot_type", None) == "browser_use"
                            and getattr(existing, "status", None) == ViewportSessionStatus.RUNNING
                            and bool(getattr(existing, "state", {}).get("connected"))
                            and existing_user_id == user_id_str
                            and existing_owner_profile_id == owner_profile_id
                            and existing_bound_ai_id == bound_ai_id
                            and existing_workspace_id == browser_workspace_id
                            and build_browser_use_ephemeral_reuse_signature(existing_config)
                            == reuse_signature
                        ):
                            logger.info(
                                "[Manager] Reusing exact-workspace implicit Browser-Use session %s",
                                existing.session_id,
                            )
                            return ViewportSessionCreationResult(
                                session=existing,
                                created=False,
                                creation_disposition="reused",
                            )
            requested_session_id = session_id or str(uuid4())
            resolved_session_id = requested_session_id
            if slot_type == "chromium_browser":
                raw_viewport_id = str(merged_config.get("viewport_id") or requested_session_id).strip() or requested_session_id
                merged_config["viewport_id"] = raw_viewport_id
                resolved_session_id = build_chromium_browser_backend_session_id(
                    viewport_id=raw_viewport_id,
                    user_id=user_id_str,
                    owner_profile_id=owner_profile_id,
                    bound_ai_id=bound_ai_id,
                )
            if owner_profile_id:
                merged_config["owner_profile_id"] = owner_profile_id
            if bound_ai_id:
                merged_config["bound_ai_id"] = bound_ai_id

            # 세션 생성
            session = session_class(
                session_id=resolved_session_id,
                config=merged_config,
                user_id=user_id_str,
                owner_profile_id=owner_profile_id,
                bound_ai_id=bound_ai_id,
            )

            # 세션 시작
            try:
                logger.info(f"[Manager] Starting session {session.session_id}...")
                await session.start()
                logger.info(
                    f"[Manager] Session {session.session_id} started. UserID: {session.user_id}, Status: {session.status.value}"
                )
            except Exception as e:
                session.set_error(str(e))
                logger.error(f"[Manager] Failed to start session {session.session_id}: {e}", exc_info=True)
                raise

            self.sessions[session.session_id] = session
            if user_id_str:
                if user_id_str not in self._user_sessions:
                    self._user_sessions[user_id_str] = []
                self._user_sessions[user_id_str].append(session.session_id)
            self._register_session_scope(
                session_id=session.session_id,
                user_id=user_id_str,
                owner_profile_id=owner_profile_id,
            )
            self._get_or_create_push_queue(session.session_id)

            # --- Redis Sync (Sharing) ---
            try:
                redis = await get_arq_pool()
                if redis:
                    try:
                        metadata = _build_viewport_redis_session_metadata(session)
                    except RemoteViewportOwnerRoutingError as exc:
                        logger.warning(
                            "[Manager] Remote viewport discovery disabled for session=%s: %s",
                            session.session_id,
                            exc,
                        )
                    else:
                        await redis.hset("kait:viewport:sessions", session.session_id, json.dumps(metadata))
                        scope_key = self._build_session_scope_key(
                            user_id=user_id_str,
                            owner_profile_id=owner_profile_id,
                        )
                        if scope_key:
                            await redis.sadd(f"kait:viewport:scope:{scope_key}", session.session_id)
                        logger.debug(f"[Manager] Synced session {session.session_id} to Redis")
            except Exception as e:
                logger.warning(
                    "[Manager] Failed to sync session to Redis "
                    "session_id=%s slot_type=%s error_type=%s error=%s",
                    session.session_id,
                    session.slot_type,
                    type(e).__name__,
                    e,
                )

            logger.info(f"[Manager] Registered session {session.session_id} (type={slot_type}) for user {user_id_str}")
            logger.debug(f"[Manager] Total active sessions: {len(self.sessions)}")

            # Emit event to sync frontend (Organic Sync)
            if user_id_str:
                try:
                    await self._publish_viewport_event(
                        user_id=user_id_str,
                        owner_profile_id=owner_profile_id,
                        mirror_to_user_scope=session.slot_type == "chromium_browser",
                        event={
                            "event": "viewport_session_created",
                            "data": {
                                "session_id": session.session_id,
                                "slot_type": session.slot_type,
                                "status": session.status.value,
                                "config": session.config,
                                "owner_profile_id": owner_profile_id,
                                "bound_ai_id": bound_ai_id,
                                "created_at": session.created_at.isoformat()
                                if hasattr(session, "created_at")
                                else None,
                            },
                        },
                    )
                except Exception as e:
                    logger.warning(f"[Manager] Failed to publish session creation event: {e}")

            return ViewportSessionCreationResult(
                session=session,
                created=True,
                creation_disposition="created",
            )

    async def create_session(
        self,
        slot_type: str,
        config: dict | None = None,
        session_id: str | None = None,
        user_id: str | UUID | None = None,
    ) -> BaseViewportSession:
        """Compatibility wrapper returning only the viewport session."""

        result = await self.create_session_with_receipt(
            slot_type=slot_type,
            config=config,
            session_id=session_id,
            user_id=user_id,
        )
        return result.session

    def _get_default_config(self, manifest: dict) -> dict:
        """manifest에서 기본 설정 추출"""
        config_schema = manifest.get("config_schema", {})
        properties = config_schema.get("properties", {})

        defaults = {}
        for key, prop in properties.items():
            if "default" in prop:
                defaults[key] = prop["default"]

        return defaults

    async def ensure_active_session(
        self,
        viewport_id: str,
        slot_type: str,
        user_id: str | UUID | None,
        session_id: str | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
    ) -> BaseViewportSession:
        """
        활성 세션 보장 (Auto-Register/Recovery).
        세션이 없으면 생성하고, 있으면 반환합니다.
        주로 WebSocket 연결 시 호출됩니다.
        """
        slot_type = _canonicalize_slot_type(slot_type) or slot_type
        user_id_str = self._normalize_user_id(user_id)
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id, fallback_user_id=user_id_str)
        bound_ai_str = str(bound_ai_id).strip() if bound_ai_id is not None else None
        if bound_ai_str == "":
            bound_ai_str = None

        desired_session_id = session_id or viewport_id
        if slot_type == "chromium_browser":
            desired_session_id = build_chromium_browser_backend_session_id(
                viewport_id=viewport_id,
                user_id=user_id,
                owner_profile_id=owner_profile_str,
                bound_ai_id=bound_ai_str,
            )

        # 1. 기존 세션 확인
        session = await self.get_session(
            desired_session_id,
            user_id=user_id_str,
            owner_profile_id=owner_profile_str,
            bound_ai_id=bound_ai_str,
        )
        if session is None:
            local_session = self.sessions.get(desired_session_id)
            if local_session is not None:
                local_user_id = self._normalize_user_id(getattr(local_session, "user_id", None))
                if user_id_str and local_user_id and local_user_id != user_id_str:
                    raise PermissionError(
                        f"Viewport session {desired_session_id} belongs to another user and cannot be replaced"
                    )
                # Exact local lookup is used only to compare and tear down a stale
                # authority/type generation. It must never be returned without the
                # mismatch checks below.
                session = local_session
        if session is None and slot_type == "chromium_browser":
            session = await self.get_session(
                viewport_id,
                user_id=user_id_str,
                owner_profile_id=None,
                bound_ai_id=None,
            )
        if session:
            owner_mismatch = bool(owner_profile_str and not self._session_owner_matches(session, owner_profile_str))
            session_bound_ai = str(session.bound_ai_id).strip() if session.bound_ai_id else None
            bound_mismatch = bool(
                bound_ai_str
                and session_bound_ai != bound_ai_str
                and not self._session_is_visible_browser_runtime(session)
            )
            slot_mismatch = not _slot_type_matches(slot_type, session.slot_type)
            if owner_mismatch or bound_mismatch or slot_mismatch:
                logger.info(
                    "[Manager] Recreating session due scope/type change(session=%s, slot=%s->%s, owner=%s->%s, bound=%s->%s)",
                    session.session_id,
                    session.slot_type,
                    slot_type,
                    session.owner_profile_id,
                    owner_profile_str,
                    session_bound_ai,
                    bound_ai_str,
                )
                if session.session_id in self.sessions:
                    existing_user_id = self._normalize_user_id(getattr(session, "user_id", None))
                    existing_owner_profile_id = self._normalize_owner_profile_id(
                        getattr(session, "owner_profile_id", None)
                    )
                    existing_bound_ai_id = self._normalize_user_id(getattr(session, "bound_ai_id", None))
                    closed = await self.close_session(
                        session.session_id,
                        user_id=existing_user_id or user_id_str,
                        owner_profile_id=existing_owner_profile_id,
                        bound_ai_id=existing_bound_ai_id,
                        resolve_remote=False,
                        reason="scope_or_slot_replaced",
                    )
                    if closed:
                        session = None
                    else:
                        raise RuntimeError(f"Failed to close mismatched viewport session: {session.session_id}")
                else:
                    logger.info(
                        "[Manager] Discarding non-local mismatched session discovery(session=%s, slot=%s, requested=%s)",
                        session.session_id,
                        session.slot_type,
                        slot_type,
                    )
                    session = None

        if session:
            if user_id and session.user_id and str(session.user_id) != str(user_id):
                logger.warning(f"[Manager] Session owner mismatch: {session.user_id} vs {user_id}")
            return session

        # 2. 없으면 생성
        logger.info(
            f"[Manager] Auto-registering session {desired_session_id} (type={slot_type}) for user {user_id}"
        )
        config: dict[str, object] = {"viewport_id": viewport_id}
        if owner_profile_str:
            config["owner_profile_id"] = owner_profile_str
        if bound_ai_str:
            config["bound_ai_id"] = bound_ai_str
        return await self.create_session(
            slot_type=slot_type,
            config=config,
            user_id=user_id_str,
            session_id=desired_session_id,
        )

    async def note_browser_control_activity(self, identity: BrowserControlSubscriptionIdentity) -> None:
        """Announce that an AI is actively controlling a browser session (opens/renews its subscription).

        Called by the browser authority service on each AI control action; the tracker debounces this
        into a stable open/idle-close subscription lifecycle over the session event stream.
        """
        await self._browser_control_subscription.note_activity(identity)

    async def close_session(
        self,
        session_id: str,
        user_id: str | UUID | None = None,
        *,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        resolve_remote: bool = True,
        reason: str = "user_request",
    ) -> bool:
        """
        세션 종료.

        Args:
            session_id: 세션 ID
            user_id: 사용자 ID (선택, 권한 확인용)

        Returns:
            성공 여부
        """
        user_id_str = self._normalize_user_id(user_id)
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id)
        bound_ai_str = self._normalize_user_id(bound_ai_id)

        session = self.sessions.get(session_id)
        if not session:
            remote_session = await self.get_session(
                session_id,
                user_id=user_id_str,
                owner_profile_id=owner_profile_str,
                bound_ai_id=bound_ai_str,
                resolve_remote=resolve_remote,
                allow_same_user_session_sharing=False,
            )
            if isinstance(remote_session, RemoteViewportSession):
                try:
                    return await remote_session.close_remote(
                        user_id=user_id_str,
                        owner_profile_id=owner_profile_str,
                        bound_ai_id=bound_ai_str,
                    )
                except Exception as exc:
                    logger.warning(f"[Manager] Remote close failed(session={session_id}): {exc}")
                    return False
            logger.debug(
                "[Manager] Close skipped: session already absent "
                "session_id=%s slot_type=unknown user_id=%s owner_profile_id=%s "
                "bound_ai_id=%s resolve_remote=%s reason=%s result=not_found",
                session_id,
                user_id_str,
                owner_profile_str,
                bound_ai_str,
                resolve_remote,
                reason,
            )
            return False

        # 사용자 권한 확인
        if user_id_str and session.user_id and str(session.user_id) != user_id_str:
            logger.warning(
                f"[Manager] Close unauthorized: User {user_id_str} tried to close session {session_id} owned by {session.user_id}"
            )
            return False

        if not self._session_owner_matches(
            session,
            owner_profile_str,
            allow_same_user_session_sharing=False,
        ):
            logger.warning(
                "[Manager] Close owner mismatch: requested=%s actual=%s session=%s",
                owner_profile_str,
                session.owner_profile_id,
                session_id,
            )
            return False

        if not self._session_bound_ai_matches(
            session,
            bound_ai_str,
            allow_same_user_session_sharing=False,
        ):
            logger.warning(
                "[Manager] Close bound_ai mismatch: requested=%s actual=%s session=%s",
                bound_ai_str,
                session.bound_ai_id,
                session_id,
            )
            return False

        try:
            await asyncio.wait_for(session.stop(), timeout=_VIEWPORT_STOP_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.error(
                "[Manager] Timed out stopping session %s after %.1fs; retaining session shell for retry",
                session_id,
                _VIEWPORT_STOP_TIMEOUT_SECONDS,
            )
            return False
        except Exception as e:
            logger.error(f"Error stopping session {session_id}: {e}", exc_info=True)
            return False

        # Close any active AI control subscription before teardown so surfaces drop the
        # "AI is controlling" affordance immediately rather than waiting for idle expiry.
        try:
            await self._browser_control_subscription.note_released(session_id, reason="session_closed")
        except Exception:
            logger.debug("[Manager] Failed to release browser control subscription(session=%s)", session_id, exc_info=True)

        # 등록 해제
        if session_id in self.sessions:
            del self.sessions[session_id]

        session_user_id = str(session.user_id) if session.user_id else None
        if session_user_id and session_user_id in self._user_sessions:
            if session_id in self._user_sessions[session_user_id]:
                self._user_sessions[session_user_id].remove(session_id)
                if not self._user_sessions[session_user_id]:
                    self._user_sessions.pop(session_user_id, None)

        session_owner_profile_id = str(session.owner_profile_id) if session.owner_profile_id else None
        self._unregister_session_scope(
            session_id=session_id,
            user_id=session_user_id or user_id_str,
            owner_profile_id=session_owner_profile_id,
        )
        self._session_push_queues.pop(session_id, None)

        # --- Redis Sync (Sharing) ---
        try:
            redis = await get_arq_pool()
            if redis:
                await redis.hdel("kait:viewport:sessions", session_id)
                scope_key = self._build_session_scope_key(
                    user_id=session_user_id or user_id_str,
                    owner_profile_id=session_owner_profile_id,
                )
                if scope_key:
                    await redis.srem(f"kait:viewport:scope:{scope_key}", session_id)
                logger.debug(f"[Manager] Removed session {session_id} from Redis")
        except Exception as e:
            logger.warning(f"[Manager] Failed to remove session from Redis: {e}")

        logger.info(f"[Manager] Closed viewport session: {session_id} (reason={reason})")

        # Emit event to sync frontend
        if session_user_id and session_user_id in self._user_sessions:  # Check implies user exists
            # session_user_id is localized above
            pass

        # User ID for event
        target_user_id = session_user_id or self._normalize_user_id(user_id)
        if target_user_id:
            try:
                await self._publish_viewport_event(
                    user_id=target_user_id,
                    owner_profile_id=session_owner_profile_id,
                    mirror_to_user_scope=session.slot_type == "chromium_browser",
                    event={"event": "viewport_session_closed", "data": {"session_id": session_id, "reason": reason}},
                )
            except Exception as e:
                logger.warning(f"[Manager] Failed to publish session close event: {e}")

        return True

    async def get_session(
        self,
        session_id: str,
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        *,
        resolve_remote: bool = True,
        allow_same_user_session_sharing: bool = False,
    ) -> BaseViewportSession | None:
        """
        세션 조회.

        Args:
            session_id: 세션 ID
            user_id: 사용자 ID (선택, 권한 확인용)

        Returns:
            세션 객체 또는 None
        """
        user_id_str = self._normalize_user_id(user_id)
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id)
        bound_ai_str = str(bound_ai_id).strip() if bound_ai_id is not None else None
        if bound_ai_str == "":
            bound_ai_str = None

        # logger.debug(f"[Manager] get_session check: {session_id} for user {user_id_str}")

        session = self.sessions.get(session_id)
        remote_owner_route_rejected = False

        # 2. Redis Lookup (if not local)
        if not session and resolve_remote:
            try:
                redis = await get_arq_pool()
                if redis:
                    data = await redis.hget("kait:viewport:sessions", session_id)
                    if data:
                        meta = self._decode_remote_session_summary(data)
                        if meta is None:
                            remote_owner_route_rejected = True
                            logger.warning(
                                "[Manager] Rejected invalid remote viewport summary(session=%s)",
                                session_id,
                            )
                        else:
                            logger.debug(f"[Manager] Session {session_id} found in Redis (Discovered)")
                            remote_slot_type = _normalize_remote_slot_type(
                                slot_type=meta.get("slot_type"),
                                config=meta.get("config") if isinstance(meta.get("config"), dict) else None,
                                state=meta.get("state") if isinstance(meta.get("state"), dict) else None,
                                session_id=session_id,
                            )
                            try:
                                session = self._remote_session_from_summary(
                                    session_id=session_id,
                                    summary=meta,
                                    slot_type=remote_slot_type or "unknown",
                                )
                            except RemoteViewportOwnerRoutingError as exc:
                                remote_owner_route_rejected = True
                                session = None
                                logger.warning(
                                    "[Manager] Rejected remote viewport owner route(session=%s): %s",
                                    session_id,
                                    exc,
                                )
                            if isinstance(session, RemoteViewportSession):
                                session.apply_remote_summary(meta)
                                try:
                                    await session.refresh_from_api(
                                        user_id=user_id_str,
                                        owner_profile_id=owner_profile_str,
                                        bound_ai_id=bound_ai_str or session.bound_ai_id,
                                    )
                                except Exception as exc:
                                    if self._is_remote_lookup_not_found(exc):
                                        session = None
                                        try:
                                            await self._remove_remote_session_records(
                                                session_id=session_id,
                                                user_id=meta.get("user_id"),
                                                owner_profile_id=meta.get("owner_profile_id"),
                                            )
                                            logger.info(
                                                f"[Manager] Pruned stale remote session discovery(session={session_id})"
                                            )
                                        except Exception as cleanup_exc:
                                            logger.warning(
                                                f"[Manager] Failed to prune stale remote session(session={session_id}): {cleanup_exc}"
                                            )
                                    logger.debug(
                                        f"[Manager] Remote session refresh failed(session={session_id}): {exc}"
                                    )
            except Exception as e:
                logger.debug(f"[Manager] Redis lookup failed: {e}")

        if remote_owner_route_rejected:
            return None

        if not session and user_id_str:
            candidate_sessions = await self.list_sessions(
                user_id=user_id_str,
                slot_type=None,
                owner_profile_id=owner_profile_str,
                bound_ai_id=bound_ai_str,
                refresh_remote=resolve_remote,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
            )
            for candidate in candidate_sessions:
                candidate_viewport_id = str(
                    getattr(candidate, "viewport_id", None)
                    or (candidate.config.get("viewport_id") if isinstance(getattr(candidate, "config", None), dict) else "")
                    or ""
                ).strip()
                if candidate_viewport_id != session_id:
                    continue
                session = candidate
                break

        if not session:
            return None

        # 사용자 권한 확인
        if user_id_str and session.user_id:
            session_owner = str(session.user_id)
            if session_owner != user_id_str:
                logger.warning(
                    f"[Manager] get_session unauthorized: RequestUser={user_id_str} vs Owner={session_owner}"
                )
                return None

        # owner_profile 권한 확인 (선택적)
        if not self._session_owner_matches(
            session,
            owner_profile_str,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        ):
            logger.debug(
                "[Manager] get_session scope mismatch "
                "session_id=%s slot_type=%s field=owner_profile_id requested=%s actual=%s "
                "same_user_sharing=%s result=rejected",
                session.session_id,
                session.slot_type,
                owner_profile_str,
                session.owner_profile_id,
                allow_same_user_session_sharing,
            )
            return None

        if not self._session_bound_ai_matches(
            session,
            bound_ai_str,
            allow_same_user_session_sharing=allow_same_user_session_sharing,
        ):
            logger.debug(
                "[Manager] get_session scope mismatch "
                "session_id=%s slot_type=%s field=bound_ai_id requested=%s actual=%s "
                "same_user_sharing=%s result=rejected",
                session.session_id,
                session.slot_type,
                bound_ai_str,
                session.bound_ai_id,
                allow_same_user_session_sharing,
            )
            return None

        return session

    async def get_session_by_type(
        self,
        slot_type: str,
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        *,
        allow_same_user_session_sharing: bool = False,
    ) -> BaseViewportSession | None:
        """
        타입으로 세션 조회.
        user_id가 주어지면 해당 사용자의 세션만 검색.
        """
        slot_type = _canonicalize_slot_type(slot_type) or slot_type
        user_id_str = self._normalize_user_id(user_id)
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id)
        bound_ai_str = str(bound_ai_id).strip() if bound_ai_id is not None else None
        if bound_ai_str == "":
            bound_ai_str = None

        for session in self.sessions.values():
            if _slot_type_matches(slot_type, session.slot_type):
                if user_id_str is None:
                    if self._session_owner_matches(
                        session,
                        owner_profile_str,
                        allow_same_user_session_sharing=allow_same_user_session_sharing,
                    ) and self._session_bound_ai_matches(
                        session,
                        bound_ai_str,
                        allow_same_user_session_sharing=allow_same_user_session_sharing,
                    ):
                        return session
                    continue
                if session.user_id and str(session.user_id) == user_id_str:
                    if not self._session_owner_matches(
                        session,
                        owner_profile_str,
                        allow_same_user_session_sharing=allow_same_user_session_sharing,
                    ):
                        continue
                    if not self._session_bound_ai_matches(
                        session,
                        bound_ai_str,
                        allow_same_user_session_sharing=allow_same_user_session_sharing,
                    ):
                        continue
                    return session
        return None

    async def list_sessions(
        self,
        user_id: str | UUID | None = None,
        slot_type: str | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        refresh_remote: bool = False,
        *,
        allow_same_user_session_sharing: bool = False,
    ) -> list[BaseViewportSession]:
        """
        세션 목록 조회.

        Args:
            user_id: 특정 사용자 세션만 (선택)
            slot_type: 특정 타입만 (선택)

        Returns:
            세션 객체 목록
        """
        slot_type = _canonicalize_slot_type(slot_type) or slot_type
        user_id_str = self._normalize_user_id(user_id)
        owner_profile_str = self._normalize_owner_profile_id(owner_profile_id)
        bound_ai_str = str(bound_ai_id).strip() if bound_ai_id is not None else None
        if bound_ai_str == "":
            bound_ai_str = None

        await self.prune_expired_browser_sessions()

        result = []
        seen_session_ids: set[str] = set()
        for session in self.sessions.values():
            # 사용자 필터
            if user_id_str:
                if not session.user_id or str(session.user_id) != user_id_str:
                    continue

            # 타입 필터
            if slot_type and not _slot_type_matches(slot_type, session.slot_type):
                continue

            # owner profile 필터
            if not self._session_owner_matches(
                session,
                owner_profile_str,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
            ):
                continue

            if not self._session_bound_ai_matches(
                session,
                bound_ai_str,
                allow_same_user_session_sharing=allow_same_user_session_sharing,
            ):
                continue

            result.append(session)
            seen_session_ids.add(session.session_id)

        scope_key = self._build_session_scope_key(user_id=user_id_str, owner_profile_id=owner_profile_str)
        scope_keys = [scope_key] if scope_key else []
        visible_fallback_scope_keys = set(
            self._build_visible_browser_fallback_scope_keys(
                user_id=user_id_str,
                owner_profile_id=owner_profile_str,
            )
            if allow_same_user_session_sharing and slot_type == CANONICAL_VISIBLE_BROWSER_SLOT_TYPE
            else []
        )
        for fallback_scope_key in visible_fallback_scope_keys:
            if fallback_scope_key not in scope_keys:
                scope_keys.append(fallback_scope_key)

        if scope_keys:
            try:
                redis = await get_arq_pool()
                if redis:
                    remote_session_sources: dict[str, set[str]] = {}
                    for candidate_scope_key in scope_keys:
                        remote_session_ids = await redis.smembers(f"kait:viewport:scope:{candidate_scope_key}")
                        for raw_session_id in remote_session_ids or []:
                            session_id = self._decode_remote_session_id(raw_session_id)
                            if session_id is None or session_id in seen_session_ids:
                                continue
                            remote_session_sources.setdefault(session_id, set()).add(candidate_scope_key)

                    requested_remote_session_ids = list(remote_session_sources)
                    remote_summaries = await self._load_remote_session_summaries(redis, requested_remote_session_ids)
                    remote_sessions: list[tuple[RemoteViewportSession, bool]] = []
                    for session_id in requested_remote_session_ids:
                        meta = remote_summaries.get(session_id)
                        meta = self._repair_same_endpoint_owner_route_summary(meta)
                        if meta is None:
                            continue
                        remote_slot_type = _normalize_remote_slot_type(
                            slot_type=meta.get("slot_type"),
                            config=meta.get("config") if isinstance(meta.get("config"), dict) else None,
                            state=meta.get("state") if isinstance(meta.get("state"), dict) else None,
                            session_id=session_id,
                        )
                        if slot_type and not _slot_type_matches(slot_type, remote_slot_type):
                            continue
                        from_visible_fallback_scope = bool(
                            remote_session_sources.get(session_id, set()).intersection(visible_fallback_scope_keys)
                        )
                        if from_visible_fallback_scope and remote_slot_type != CANONICAL_VISIBLE_BROWSER_SLOT_TYPE:
                            continue
                        if from_visible_fallback_scope and str(meta.get("user_id") or "") != (user_id_str or ""):
                            continue
                        try:
                            session = self._remote_session_from_summary(
                                session_id=session_id,
                                summary=meta,
                                slot_type=remote_slot_type or "unknown",
                            )
                        except RemoteViewportOwnerRoutingError as exc:
                            logger.warning(
                                "[Manager] Rejected remote viewport owner route(session=%s): %s",
                                session_id,
                                exc,
                            )
                            continue
                        session.apply_remote_summary(meta)
                        remote_sessions.append((session, from_visible_fallback_scope))

                    if refresh_remote and remote_sessions:
                        fallback_sessions = [
                            session for session, from_fallback in remote_sessions if from_fallback
                        ]
                        scoped_sessions = [
                            session for session, from_fallback in remote_sessions if not from_fallback
                        ]
                        refreshed_sessions: list[RemoteViewportSession] = []
                        if scoped_sessions:
                            refreshed_sessions.extend(
                                await self._refresh_remote_sessions(
                                    scoped_sessions,
                                    user_id=user_id_str,
                                    owner_profile_id=owner_profile_str,
                                )
                            )
                        if fallback_sessions:
                            refreshed_sessions.extend(
                                await self._refresh_remote_sessions(
                                    fallback_sessions,
                                    user_id=user_id_str,
                                    owner_profile_id=None,
                                )
                            )
                        refreshed_by_id = {session.session_id: session for session in refreshed_sessions}
                        remote_sessions = [
                            (refreshed_by_id[session.session_id], from_fallback)
                            for session, from_fallback in remote_sessions
                            if session.session_id in refreshed_by_id
                        ]

                    for session, from_visible_fallback_scope in remote_sessions:
                        if not from_visible_fallback_scope and not self._session_owner_matches(
                            session,
                            owner_profile_str,
                            allow_same_user_session_sharing=allow_same_user_session_sharing,
                        ):
                            continue
                        if not self._session_bound_ai_matches(
                            session,
                            bound_ai_str,
                            allow_same_user_session_sharing=allow_same_user_session_sharing,
                        ):
                            continue

                        result.append(session)
                        seen_session_ids.add(session.session_id)
            except Exception as exc:
                logger.debug(f"[Manager] Remote session list lookup failed(scopes={scope_keys}): {exc}")

        return result

    def get_user_sessions(self, user_id: str | UUID) -> list[BaseViewportSession]:
        """사용자의 모든 세션 조회"""
        user_id_str = self._normalize_user_id(user_id)
        if not user_id_str:
            return []

        session_ids = self._user_sessions.get(user_id_str, [])
        return [self.sessions[sid] for sid in session_ids if sid in self.sessions]

    async def close_user_sessions(self, user_id: str | UUID) -> int:
        """사용자의 모든 세션 종료"""
        user_id_str = self._normalize_user_id(user_id)
        if not user_id_str:
            return 0

        session_ids = list(self._user_sessions.get(user_id_str, []))
        count = 0
        for session_id in session_ids:
            if await self.close_session(session_id, user_id=user_id_str):
                count += 1
        return count

    async def handle_action(
        self,
        session_id: str,
        action: str,
        params: dict | None = None,
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
        *,
        resolve_remote: bool = True,
    ) -> dict[str, object] | None:
        """
        세션 액션 처리.

        Args:
            session_id: 세션 ID
            action: 액션 이름
            params: 액션 파라미터
            user_id: 사용자 ID (선택, 권한 확인용)

        Returns:
            액션 결과 또는 None (세션 없음)
        """
        session = await self.get_session(
            session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
            resolve_remote=resolve_remote,
        )
        if not session:
            return None

        snapshot = session.get_state_snapshot()
        status_value = snapshot.get("status") if isinstance(snapshot, dict) else None
        effective_status = session.status
        if isinstance(status_value, str):
            try:
                effective_status = ViewportSessionStatus(status_value)
            except ValueError:
                effective_status = session.status

        allow_pending_visible_browser_action = (
            effective_status == ViewportSessionStatus.PENDING
            and not isinstance(session, RemoteViewportSession)
            and _canonicalize_slot_type(getattr(session, "slot_type", None)) == CANONICAL_VISIBLE_BROWSER_SLOT_TYPE
        )
        if effective_status != ViewportSessionStatus.RUNNING and not allow_pending_visible_browser_action:
            return {"success": False, "error": f"Session not running (status={effective_status})"}

        try:
            # Chromium-attached sessions can be observed as PENDING in the brief
            # interval between Desktop registration and controller publication.
            # Their slot-owned action entry refreshes the scoped controller and
            # either self-heals to RUNNING or returns a truthful disconnected error.
            result = await session.handle_action(action, params or {})
            session.updated_at = datetime.now(UTC)
            return result
        except Exception as e:
            logger.error(f"Action '{action}' failed on session {session_id}: {e}")
            return {"success": False, "error": str(e)}

    async def stream_session(
        self,
        session_id: str,
        user_id: str | UUID | None = None,
        owner_profile_id: str | UUID | None = None,
        bound_ai_id: str | UUID | None = None,
    ) -> AsyncIterator[dict]:
        """
        세션 SSE 스트림.

        Args:
            session_id: 세션 ID
            user_id: 사용자 ID (선택, 권한 확인용)

        Yields:
            상태 업데이트 이벤트
        """
        session = await self.get_session(
            session_id,
            user_id=user_id,
            owner_profile_id=owner_profile_id,
            bound_ai_id=bound_ai_id,
        )
        if not session:
            yield {"type": "error", "message": "Session not found"}
            return

        push_queue = self._get_or_create_push_queue(session_id)
        session_updates = session.stream_updates().__aiter__()
        session_task = asyncio.create_task(session_updates.__anext__())
        pushed_task = asyncio.create_task(push_queue.get())

        try:
            while True:
                done, _ = await asyncio.wait(
                    {session_task, pushed_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )

                if pushed_task in done:
                    try:
                        pushed_event = pushed_task.result()
                    except Exception:
                        pushed_event = None
                    if isinstance(pushed_event, dict):
                        yield pushed_event
                    pushed_task = asyncio.create_task(push_queue.get())

                if session_task in done:
                    try:
                        session_event = session_task.result()
                    except StopAsyncIteration:
                        break
                    except Exception as e:
                        logger.error(f"Stream error for session {session_id}: {e}")
                        yield {"type": "error", "message": str(e)}
                        break
                    else:
                        yield session_event
                    session_task = asyncio.create_task(session_updates.__anext__())
        except Exception as e:
            logger.error(f"Stream error for session {session_id}: {e}")
            yield {"type": "error", "message": str(e)}
        finally:
            for task in (session_task, pushed_task):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(session_task, pushed_task, return_exceptions=True)
            close_session_updates = getattr(session_updates, "aclose", None)
            if callable(close_session_updates):
                try:
                    await close_session_updates()
                except Exception:
                    pass

    async def push_owner_segment_updates(
        self,
        *,
        user_id: str | UUID | None,
        owner_profile_id: str | UUID | None,
        ai_instance_id: str | UUID | None,
        source_session_id: str | UUID | None,
        segments: list[dict[str, object]],
    ) -> int:
        """
        Push visual/app segment updates to sessions bound to (user_id, owner_profile_id).
        """
        if not segments:
            return 0

        scope_key = self._build_session_scope_key(user_id=user_id, owner_profile_id=owner_profile_id)
        if not scope_key:
            return 0

        target_session_ids = list(self._scoped_sessions.get(scope_key, []))
        if not target_session_ids:
            return 0

        ai_instance_id_str = str(ai_instance_id) if ai_instance_id else None
        source_session_id_str = str(source_session_id) if source_session_id else None
        timestamp = datetime.now(UTC).isoformat()
        owner_profile_id_str = self._normalize_owner_profile_id(owner_profile_id)

        events_to_push: list[dict[str, object]] = []
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            segment_type = str(segment.get("type") or "").strip().lower()
            if segment_type not in {"visual_block", "app"}:
                continue
            payload = dict(segment)
            payload["ai_instance_id"] = ai_instance_id_str
            payload["source_session_id"] = source_session_id_str
            payload["owner_profile_id"] = owner_profile_id_str
            payload["timestamp"] = timestamp
            events_to_push.append(
                {
                    "type": segment_type,
                    "data": payload,
                }
            )
        if not events_to_push:
            return 0

        delivered = 0
        for target_session_id in target_session_ids:
            if target_session_id not in self.sessions:
                self._session_push_queues.pop(target_session_id, None)
                continue
            queue = self._get_or_create_push_queue(target_session_id)
            session_delivered = False
            try:
                for event_payload in events_to_push:
                    queue.put_nowait(event_payload)
                session_delivered = True
            except asyncio.QueueFull:
                try:
                    for event_payload in events_to_push:
                        queue.get_nowait()
                        queue.put_nowait(event_payload)
                    session_delivered = True
                except Exception:
                    logger.debug("[Manager] Dropped pushed segment event for session=%s (queue full)", target_session_id)
            except Exception as exc:
                logger.debug("[Manager] Failed to push owner segment update(session=%s): %s", target_session_id, exc)
            if session_delivered:
                delivered += 1

        return delivered

    def get_active_session_count(self) -> int:
        """활성 세션 수"""
        return len(self.sessions)

    def get_sessions_by_type(self) -> dict[str, int]:
        """타입별 세션 수"""
        by_type: dict[str, int] = {}
        for session in self.sessions.values():
            by_type[session.slot_type] = by_type.get(session.slot_type, 0) + 1
        return by_type

    def get_session_stats(self) -> dict:
        """세션 통계"""
        by_type: dict[str, int] = {}
        by_status: dict[str, int] = {}

        for session in self.sessions.values():
            by_type[session.slot_type] = by_type.get(session.slot_type, 0) + 1
            by_status[session.status.value] = by_status.get(session.status.value, 0) + 1

        return {
            "total": len(self.sessions),
            "by_type": by_type,
            "by_status": by_status,
            "user_count": len(self._user_sessions),
            "owner_profile_count": len(
                {
                    str(session.owner_profile_id).strip()
                    for session in self.sessions.values()
                    if session.owner_profile_id
                }
            ),
            "owner_scope_count": len(self._scoped_sessions),
        }

    @classmethod
    def get_instance(cls) -> "ViewportSessionManager":
        """Get singleton instance"""
        if not hasattr(cls, "_instance"):
            cls._instance = cls()
        return cls._instance


def get_viewport_manager() -> ViewportSessionManager:
    """Get global ViewportSessionManager instance."""
    return ViewportSessionManager.get_instance()
