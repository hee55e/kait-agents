"""Connector authentication capability and runtime-status contracts (SSOT)."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any, Final

AUTH_MODE_NONE: Final[str] = "none"
AUTH_MODE_OAUTH2: Final[str] = "oauth2"
AUTH_MODE_OAUTH2_DEVICE: Final[str] = "oauth2_device"
AUTH_MODE_OAUTH1: Final[str] = "oauth1"
AUTH_MODE_TOKEN: Final[str] = "token"
AUTH_MODE_BEARER: Final[str] = "bearer"
AUTH_MODE_AKSK_JWT: Final[str] = "aksk_jwt"
AUTH_MODE_GATEWAY_TOKEN: Final[str] = "gateway_token"
AUTH_MODE_BOT_TOKEN: Final[str] = "bot_token"

AUTH_MODE_STATIC_CREDENTIAL_PAIR: Final[str] = "static_credential_pair"

AUTH_MODE_COUPANG_HMAC: Final[str] = "coupang_hmac"

CONNECTOR_APPLICATION_OWNERSHIP_VALUES: Final[frozenset[str]] = frozenset(
    {
        "kait_managed",
        "deployment_managed",
        "user_byo",
        "dynamic_registration",
        "client_metadata_document",
        "provider_cli",
        "workload_identity",
    }
)


CONNECTOR_OAUTH_REFRESH_POLICY_VALUES: Final[frozenset[str]] = frozenset(
    {
        "none",
        "preserve_if_omitted",
        "replace_if_present",
        "rotating_must_replace",
    }
)

CONNECTOR_OAUTH_CLIENT_AUTH_METHOD_VALUES: Final[frozenset[str]] = frozenset(
    {
        "basic",
        "client_secret_post",
        "none",
        "conditional_client_secret_post",
    }
)
CONNECTOR_OAUTH_CALLBACK_REQUEST_ENCODING_VALUES: Final[frozenset[str]] = frozenset(
    {"form", "json"}
)
CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES: Final[frozenset[str]] = frozenset(
    {"form", "json"}
)

STATUS_CONNECTED: Final[str] = "connected"
STATUS_DISCONNECTED: Final[str] = "disconnected"
STATUS_PENDING: Final[str] = "pending"
STATUS_EXPIRED: Final[str] = "expired"
STATUS_REAUTH_REQUIRED: Final[str] = "reauth_required"
STATUS_INVALID_CONFIG: Final[str] = "invalid_config"
STATUS_ERROR: Final[str] = "error"

READINESS_STAGE_CATALOG: Final[str] = "catalog"
READINESS_STAGE_CONFIGURATION: Final[str] = "configuration"
READINESS_STAGE_AUTH: Final[str] = "auth"
READINESS_STAGE_RUNTIME: Final[str] = "runtime"
READINESS_STAGE_TOOLS: Final[str] = "tools"
READINESS_STAGE_PROVIDER: Final[str] = "provider"
READINESS_STAGE_READY: Final[str] = "ready"

AVAILABILITY_ENABLED: Final[str] = "enabled"
AVAILABILITY_LIVE_UNVERIFIED: Final[str] = "live_unverified"
AVAILABILITY_BACKEND_ONLY: Final[str] = "backend_only"
AVAILABILITY_GUIDANCE_ONLY: Final[str] = "guidance_only"
AVAILABILITY_PROVIDER_PREVIEW: Final[str] = "provider_preview"
AVAILABILITY_DEPRECATED: Final[str] = "deprecated"
AVAILABILITY_DISABLED_PENDING_HANDLER: Final[str] = "disabled_pending_handler"

_SELECTABLE_AVAILABILITY_STATUSES: Final[set[str]] = {
    AVAILABILITY_ENABLED,
    AVAILABILITY_LIVE_UNVERIFIED,
    AVAILABILITY_PROVIDER_PREVIEW,
    AVAILABILITY_DEPRECATED,
}
_SELECTABLE_AUTH_IMPLEMENTATION_STATUSES: Final[set[str]] = {"enabled", "compatibility_only"}

_AUTH_MODES_REQUIRE_REAUTH: Final[set[str]] = {
    AUTH_MODE_OAUTH2,
    AUTH_MODE_OAUTH2_DEVICE,
    AUTH_MODE_OAUTH1,
    AUTH_MODE_TOKEN,
    AUTH_MODE_BEARER,
    AUTH_MODE_AKSK_JWT,
    AUTH_MODE_GATEWAY_TOKEN,
    AUTH_MODE_BOT_TOKEN,
    AUTH_MODE_STATIC_CREDENTIAL_PAIR,

    AUTH_MODE_COUPANG_HMAC,
}

_RAW_ERROR_STATES: Final[set[str]] = {
    "error",
    "failed",
    "auth_error",
    "reauth_required",
    "unauthorized",
}

_RAW_EXPIRED_STATES: Final[set[str]] = {"expired", "token_expired"}
_RAW_PENDING_STATES: Final[set[str]] = {"pending", "connecting"}


@dataclass(frozen=True, slots=True)
class ConnectorAuthMode:
    """One structured definition-level authentication mode.

    ``legacy_alias`` is the compatibility value projected into ``auth_type`` /
    ``auth_modes``. ``id`` is the durable canonical identity used by new
    authoring and UI surfaces.
    """

    id: str
    legacy_alias: str
    protocol: str
    flow: str
    provisioning: str
    credential_kind: str
    runtime_scheme: str
    refresh_policy: str
    implementation_status: str
    application_ownership: str
    credential_owner: str | None = None
    surface_owner: str | None = None
    client_type: str | None = None
    pkce: str | None = None
    selectable: bool = True

    @property
    def runtime_mode(self) -> str:
        return normalize_connector_auth_mode(self.legacy_alias)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "legacy_alias": self.legacy_alias,
            "protocol": self.protocol,
            "flow": self.flow,
            "provisioning": self.provisioning,
            "credential_kind": self.credential_kind,
            "runtime_scheme": self.runtime_scheme,
            "refresh_policy": self.refresh_policy,
            "implementation_status": self.implementation_status,
            "application_ownership": self.application_ownership,
            "selectable": self.selectable,
        }
        for key in ("credential_owner", "surface_owner", "client_type", "pkce"):
            value = getattr(self, key)
            if value:
                result[key] = value
        return result


@dataclass(frozen=True, slots=True)
class ConnectorAuthCapability:

    """Normalized definition-level auth capability.

    ``primary_mode`` and ``supported_modes`` intentionally remain normalized
    legacy runtime aliases so existing dispatch consumers keep working. The
    canonical structured IDs and mode descriptors are exposed through
    ``primary_mode_id``, ``modes``, and :meth:`to_dict`.
    """

    primary_mode: str
    supported_modes: tuple[str, ...]
    primary_mode_id: str
    modes: tuple[ConnectorAuthMode, ...]

    @property
    def primary_definition(self) -> ConnectorAuthMode:
        for mode in self.modes:
            if mode.id == self.primary_mode_id:
                return mode
        return self.modes[0]

    @property
    def primary_legacy_alias(self) -> str:
        return self.primary_definition.legacy_alias

    @property
    def supported_legacy_aliases(self) -> tuple[str, ...]:
        """All compatibility aliases, including non-selectable future modes."""
        return tuple(mode.legacy_alias for mode in self.modes)

    @property
    def selectable_legacy_aliases(self) -> tuple[str, ...]:
        return tuple(mode.legacy_alias for mode in self.modes if mode.selectable)

    def supports(self, mode: str | None) -> bool:
        candidate = str(mode or "").strip().lower()
        normalized = normalize_connector_auth_mode(candidate)
        return normalized in self.supported_modes or any(
            candidate == item.id and item.selectable for item in self.modes
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary_mode": self.primary_mode_id,
            "supported_modes": [mode.to_dict() for mode in self.modes],
        }


@dataclass(frozen=True, slots=True)
class ConnectorOAuthCallbackPolicy:
    """Normalized authorization-code token request policy."""

    client_auth_method: str
    request_encoding: str
    use_pkce: bool


@dataclass(frozen=True, slots=True)
class ConnectorOAuthRefreshPolicy:
    """Normalized refresh request and refresh-token lifecycle policy."""

    client_auth_method: str
    request_encoding: str
    include_client_id: bool
    refresh_token_policy: str


@dataclass(frozen=True, slots=True)
class ConnectorOAuthTokenPolicy:
    """One normalized callback + refresh request-policy contract."""

    callback: ConnectorOAuthCallbackPolicy
    refresh: ConnectorOAuthRefreshPolicy


@dataclass(frozen=True, slots=True)
class ConnectorAvailability:
    """Definition lifecycle/selection contract with legacy ``is_ready`` projection."""

    status: str
    selectable: bool
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": self.status,
            "selectable": self.selectable,
        }
        if self.reason:
            result["reason"] = self.reason
        return result


@dataclass(frozen=True, slots=True)
class ConnectorReadiness:
    """Shared additive readiness contract for catalog and instance projections."""

    ready: bool
    stage: str
    checks: dict[str, str]
    next_actions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "stage": self.stage,
            "checks": dict(self.checks),
            "next_actions": list(self.next_actions),
            "warnings": list(self.warnings),
        }


MAX_OAUTH_SCOPE_COUNT: Final[int] = 128
MAX_OAUTH_SCOPE_BYTES: Final[int] = 2_048
MAX_OAUTH_SCOPE_AGGREGATE_BYTES: Final[int] = 32_768
_ASCII_SCOPE_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[^ \t\r\n\f\v]+")


def normalize_oauth_scopes(value: Any) -> tuple[str, ...]:
    """Normalize bounded OAuth scope strings/arrays into exact sorted unique values.

    Provider scope strings are split only on ASCII whitespace. Scope values are
    opaque and therefore never case-folded, prefix-matched, or substring-matched.
    Parsed occurrences are bounded before deduplication so repeated or malformed
    provider input cannot make callback/refresh normalization unbounded.
    """
    if value is None:
        return ()

    if isinstance(value, str):
        candidates = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        if len(value) > MAX_OAUTH_SCOPE_COUNT:
            raise ValueError(
                f"OAuth scope input exceeds {MAX_OAUTH_SCOPE_COUNT} values"
            )
        candidates = value
    else:
        return ()

    normalized: set[str] = set()
    parsed_count = 0
    aggregate_bytes = 0
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        candidate_bytes = len(candidate.encode("utf-8"))
        aggregate_bytes += candidate_bytes
        if aggregate_bytes > MAX_OAUTH_SCOPE_AGGREGATE_BYTES:
            raise ValueError(
                "OAuth scope input exceeds "
                f"{MAX_OAUTH_SCOPE_AGGREGATE_BYTES} aggregate UTF-8 bytes"
            )
        for match in _ASCII_SCOPE_TOKEN_RE.finditer(candidate):
            scope = match.group(0)
            parsed_count += 1
            if parsed_count > MAX_OAUTH_SCOPE_COUNT:
                raise ValueError(
                    f"OAuth scope input exceeds {MAX_OAUTH_SCOPE_COUNT} values"
                )
            if len(scope) > MAX_OAUTH_SCOPE_BYTES:
                raise ValueError(
                    f"OAuth scope exceeds {MAX_OAUTH_SCOPE_BYTES} UTF-8 bytes"
                )
            scope_bytes = len(scope.encode("utf-8"))
            if scope_bytes > MAX_OAUTH_SCOPE_BYTES:
                raise ValueError(
                    f"OAuth scope exceeds {MAX_OAUTH_SCOPE_BYTES} UTF-8 bytes"
                )
            normalized.add(scope)
    return tuple(sorted(normalized))


def normalize_connector_auth_mode(auth_type: str | None, connector_type: str | None = None) -> str:
    """Normalize manifest/tool auth_type to a canonical auth_mode."""
    normalized = str(auth_type or "").strip().lower()

    if normalized in {"", "none", "noauth", "anonymous"}:
        return AUTH_MODE_NONE
    if normalized == AUTH_MODE_OAUTH2:
        return AUTH_MODE_OAUTH2
    if normalized in {AUTH_MODE_OAUTH2_DEVICE, "oauth2-device", "device_code", "device_flow"}:
        return AUTH_MODE_OAUTH2_DEVICE
    if normalized in {"oauth1", "oauth1_manual"}:
        return AUTH_MODE_OAUTH1
    if normalized == AUTH_MODE_TOKEN:
        return AUTH_MODE_TOKEN
    if normalized == AUTH_MODE_BEARER:
        return AUTH_MODE_BEARER
    if normalized in {AUTH_MODE_AKSK_JWT, "access_key_secret_key", "aksk"}:
        return AUTH_MODE_AKSK_JWT
    if normalized in {AUTH_MODE_GATEWAY_TOKEN, "gateway-token", "gateway"}:
        return AUTH_MODE_GATEWAY_TOKEN
    if normalized in {AUTH_MODE_BOT_TOKEN, "bot-token", "bot_token"}:
        return AUTH_MODE_BOT_TOKEN

    if normalized in {AUTH_MODE_STATIC_CREDENTIAL_PAIR, "static-credential-pair", "credential_pair"}:
        return AUTH_MODE_STATIC_CREDENTIAL_PAIR

    if normalized in {AUTH_MODE_COUPANG_HMAC, "coupang-hmac", "hmac_credentials"}:
        return AUTH_MODE_COUPANG_HMAC

    if str(connector_type or "").strip().lower() == "native":
        return AUTH_MODE_NONE

    return normalized or AUTH_MODE_NONE


def connector_auth_implementation_is_selectable(implementation_status: str | None) -> bool:
    """Derive mode selectability from the canonical implementation lifecycle."""
    return str(implementation_status or "").strip().lower() in _SELECTABLE_AUTH_IMPLEMENTATION_STATUSES


def connector_availability_status_is_selectable(status: str | None) -> bool:
    """Derive definition selectability from the canonical availability lifecycle."""
    return str(status or "").strip().lower() in _SELECTABLE_AVAILABILITY_STATUSES


def normalize_connector_oauth_refresh_policy(
    value: Any,
    *,
    default: str = "none",
) -> str:
    """Normalize the closed connector OAuth refresh-token lifecycle vocabulary."""
    normalized = str(value or default).strip().lower()
    if normalized not in CONNECTOR_OAUTH_REFRESH_POLICY_VALUES:
        allowed = ", ".join(sorted(CONNECTOR_OAUTH_REFRESH_POLICY_VALUES))
        raise ValueError(
            f"Invalid connector OAuth refresh_policy {normalized!r}; expected one of: {allowed}"
        )
    return normalized


def normalize_connector_oauth_client_auth_method(
    value: Any,
    *,
    default: str = "client_secret_post",
) -> str:
    """Normalize callback/refresh client authentication into one closed vocabulary."""
    normalized = str(value or default).strip().lower()
    legacy_aliases = {"public": "none", "pkce": "none", "post": "client_secret_post"}
    normalized = legacy_aliases.get(normalized, normalized)
    if normalized not in CONNECTOR_OAUTH_CLIENT_AUTH_METHOD_VALUES:
        allowed = ", ".join(sorted(CONNECTOR_OAUTH_CLIENT_AUTH_METHOD_VALUES))
        raise ValueError(
            f"Invalid connector OAuth client_auth_method {normalized!r}; expected one of: {allowed}"
        )
    return normalized


def _normalize_connector_oauth_request_encoding(
    value: Any,
    *,
    allowed: frozenset[str],
    field: str,
    default: str = "form",
) -> str:
    normalized = str(value or default).strip().lower()
    if normalized not in allowed:
        expected = ", ".join(sorted(allowed))
        raise ValueError(f"Invalid connector OAuth {field} {normalized!r}; expected one of: {expected}")
    return normalized


def normalize_connector_oauth_refresh_request_encoding(
    refresh_config: dict[str, Any] | None,
    *,
    default: str = "form",
) -> str:
    """Validate both legacy refresh encoding aliases before choosing one canonical value."""
    config = refresh_config if isinstance(refresh_config, dict) else {}
    authored: dict[str, str] = {}
    for field in ("request_encoding", "body_format"):
        if field not in config:
            continue
        authored[field] = _normalize_connector_oauth_request_encoding(
            config.get(field),
            allowed=CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES,
            field=f"refresh request_encoding alias {field}",
            default="",
        )

    if len(set(authored.values())) > 1:
        raise ValueError(
            "Connector OAuth refresh request_encoding and body_format aliases diverge"
        )
    if "request_encoding" in authored:
        return authored["request_encoding"]
    if "body_format" in authored:
        return authored["body_format"]
    return _normalize_connector_oauth_request_encoding(
        default,
        allowed=CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES,
        field="refresh request_encoding",
    )


def build_oauth_refresh_token_request_kwargs(
    *,
    source_token: str,
    client_id: str | None,
    client_secret: str | None,
    client_auth_method: str,
    request_encoding: str,
    include_client_id: bool,
    token_param: str,
    grant_type: str,
    resource: str | None,
) -> dict[str, Any]:
    """Build the canonical OAuth refresh request shape without I/O or persistence."""
    auth_method = normalize_connector_oauth_client_auth_method(client_auth_method)
    encoding = str(request_encoding or "form").strip().lower()
    if encoding not in CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES:
        raise ValueError(
            "OAuth refresh request_encoding must be form or json; "
            "URL query encoding is forbidden for secret-bearing refresh requests"
        )
    if not token_param:
        raise ValueError("OAuth refresh token_param must not be empty")

    normalized_client_id = (
        client_id.strip()
        if isinstance(client_id, str) and client_id.strip()
        else None
    )
    normalized_client_secret = (
        client_secret.strip()
        if isinstance(client_secret, str) and client_secret.strip()
        else None
    )

    request_data: dict[str, Any] = {
        "grant_type": str(grant_type or "refresh_token"),
        token_param: source_token,
    }
    if isinstance(resource, str) and resource.strip():
        request_data["resource"] = resource.strip()

    headers: dict[str, str] = {"Accept": "application/json"}
    if auth_method == "basic":
        if not normalized_client_id or not normalized_client_secret:
            raise ValueError("OAuth Basic refresh authentication requires client credentials")
        basic_raw = f"{normalized_client_id}:{normalized_client_secret}"
        basic_encoded = base64.b64encode(basic_raw.encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {basic_encoded}"
    elif auth_method == "none":
        if include_client_id:
            if not normalized_client_id:
                raise ValueError("Public OAuth refresh authentication requires client_id")
            request_data["client_id"] = normalized_client_id
    elif auth_method == "conditional_client_secret_post":
        if include_client_id:
            if not normalized_client_id:
                raise ValueError("Conditional OAuth refresh authentication requires client_id")
            request_data["client_id"] = normalized_client_id
        if normalized_client_secret:
            request_data["client_secret"] = normalized_client_secret
    else:
        if include_client_id:
            if not normalized_client_id:
                raise ValueError("OAuth refresh authentication requires client_id")
            request_data["client_id"] = normalized_client_id
        if not normalized_client_secret:
            raise ValueError("OAuth client_secret_post refresh authentication requires client_secret")
        request_data["client_secret"] = normalized_client_secret

    request_kwargs: dict[str, Any] = {"headers": headers}
    if encoding == "json":
        headers["Content-Type"] = "application/json"
        request_kwargs["json"] = request_data
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        request_kwargs["data"] = request_data
    return request_kwargs


def resolve_oauth_refresh_token(
    *,
    policy: str,
    existing_refresh_token: str | None,
    returned_refresh_token: Any,
) -> str | None:
    """Resolve one provider response into canonical refresh-token state.

    The helper is deliberately secret-value agnostic: errors identify only the
    lifecycle contract and never include credential contents.
    """
    normalized_policy = normalize_connector_oauth_refresh_policy(policy)
    existing = (
        existing_refresh_token.strip()
        if isinstance(existing_refresh_token, str) and existing_refresh_token.strip()
        else None
    )
    returned = (
        returned_refresh_token.strip()
        if isinstance(returned_refresh_token, str) and returned_refresh_token.strip()
        else None
    )

    if normalized_policy == "none":
        return None
    if normalized_policy in {"preserve_if_omitted", "replace_if_present"}:
        return returned or existing
    if returned is None:
        raise ValueError(
            "OAuth refresh policy rotating_must_replace requires a newly returned refresh token"
        )
    return returned


def _legacy_application_ownership(
    runtime_mode: str,
    connector_config: dict[str, Any] | None,
) -> str:
    """Synthesize a compatibility ownership value without claiming new runtime support."""
    config = connector_config or {}
    if runtime_mode == AUTH_MODE_NONE:
        return "kait_managed"
    if runtime_mode in {AUTH_MODE_OAUTH2, AUTH_MODE_OAUTH2_DEVICE}:
        dcr = config.get("dynamic_client_registration")
        if isinstance(dcr, dict) and bool(dcr.get("enabled")):
            return "dynamic_registration"
        return "deployment_managed"
    return "user_byo"


def _legacy_auth_mode_defaults(
    raw_mode: str | None,
    *,
    connector_type: str | None = None,
    connector_config: dict[str, Any] | None = None,
) -> ConnectorAuthMode:
    legacy_alias = str(raw_mode or "").strip().lower() or AUTH_MODE_NONE
    runtime_mode = normalize_connector_auth_mode(legacy_alias, connector_type)
    defaults: dict[str, tuple[str, str, str, str, str, str]] = {
        AUTH_MODE_NONE: ("none", "none", "none", "none", "none", "none"),
        AUTH_MODE_OAUTH2: (
            "oauth2_authorization_code",
            "oauth2",
            "authorization_code",
            "interactive",
            "oauth_access_token",
            "bearer",
        ),
        AUTH_MODE_OAUTH2_DEVICE: (
            "oauth2_device_authorization",
            "oauth2",
            "device_authorization",
            "interactive",
            "oauth_access_token",
            "bearer",
        ),
        AUTH_MODE_OAUTH1: (
            "oauth1_manual",
            "oauth1",
            "manual_credential",
            "manual",
            "oauth1_token",
            "oauth1_signed_header",
        ),
        AUTH_MODE_TOKEN: ("token", "static_token", "manual_credential", "manual", "static_token", "bearer"),
        AUTH_MODE_BEARER: ("bearer_token", "static_token", "manual_credential", "manual", "bearer_token", "bearer"),
        AUTH_MODE_AKSK_JWT: (
            "aksk_derived_jwt",
            "derived_jwt",
            "manual_credential",
            "manual",
            "access_key_secret_key",
            "derived_bearer",
        ),
        AUTH_MODE_GATEWAY_TOKEN: (
            "gateway_token",
            "static_token",
            "manual_credential",
            "manual",
            "gateway_token",
            "bearer",
        ),
        AUTH_MODE_BOT_TOKEN: (
            "bot_token",
            "bot_token",
            "manual_credential",
            "manual",
            "bot_token",
            "custom_header",
        ),
        AUTH_MODE_STATIC_CREDENTIAL_PAIR: (
            "static_credential_pair",
            "api_key",
            "manual_credential",
            "manual",
            "static_credential_pair",
            "custom_header",
        ),
        AUTH_MODE_COUPANG_HMAC: (
            "coupang_hmac",
            "hmac",
            "manual_credential",
            "manual",
            "access_key_secret_key",
            "request_hmac",
        ),
    }
    mode_id, protocol, flow, provisioning, credential_kind, runtime_scheme = defaults.get(
        runtime_mode,
        (runtime_mode, runtime_mode, "manual_credential", "manual", runtime_mode, "custom_header"),
    )
    refresh_policy = normalize_connector_oauth_refresh_policy(
        "preserve_if_omitted"
        if runtime_mode in {AUTH_MODE_OAUTH2, AUTH_MODE_OAUTH2_DEVICE}
        else "none"
    )
    return ConnectorAuthMode(
        id=mode_id,
        legacy_alias=legacy_alias,
        protocol=protocol,
        flow=flow,
        provisioning=provisioning,
        credential_kind=credential_kind,
        runtime_scheme=runtime_scheme,
        refresh_policy=refresh_policy,
        implementation_status="enabled",
        application_ownership=_legacy_application_ownership(runtime_mode, connector_config),
        selectable=True,
    )


def _parse_structured_auth_mode(raw_mode: dict[str, Any]) -> ConnectorAuthMode:
    implementation_status = str(raw_mode.get("implementation_status") or "enabled").strip().lower()
    selectable = connector_auth_implementation_is_selectable(implementation_status)
    application_ownership = str(raw_mode.get("application_ownership") or "").strip().lower()
    if application_ownership not in CONNECTOR_APPLICATION_OWNERSHIP_VALUES:
        allowed = ", ".join(sorted(CONNECTOR_APPLICATION_OWNERSHIP_VALUES))
        raise ValueError(
            f"Invalid connector auth application_ownership {application_ownership!r}; expected one of: {allowed}"
        )
    return ConnectorAuthMode(
        id=str(raw_mode.get("id") or "").strip().lower(),
        legacy_alias=str(raw_mode.get("legacy_alias") or "").strip().lower(),
        protocol=str(raw_mode.get("protocol") or "").strip().lower(),
        flow=str(raw_mode.get("flow") or "").strip().lower(),
        provisioning=str(raw_mode.get("provisioning") or "").strip().lower(),
        credential_kind=str(raw_mode.get("credential_kind") or "").strip().lower(),
        runtime_scheme=str(raw_mode.get("runtime_scheme") or "").strip().lower(),
        refresh_policy=normalize_connector_oauth_refresh_policy(raw_mode.get("refresh_policy")),
        implementation_status=implementation_status,
        application_ownership=application_ownership,
        credential_owner=str(raw_mode.get("credential_owner") or "").strip().lower() or None,
        surface_owner=str(raw_mode.get("surface_owner") or "").strip().lower() or None,
        client_type=str(raw_mode.get("client_type") or "").strip().lower() or None,
        pkce=str(raw_mode.get("pkce") or "").strip().lower() or None,
        selectable=selectable,
    )


def get_connector_auth_capability(
    connector_config: dict[str, Any] | None,
    *,
    connector_type: str | None = None,
) -> ConnectorAuthCapability:
    """Resolve canonical structured and legacy manifest auth fields at one boundary."""
    config = connector_config or {}
    resolved_connector_type = connector_type or config.get("connector_type")
    structured = config.get("auth_capability")
    if isinstance(structured, dict) and isinstance(structured.get("supported_modes"), list):
        modes = tuple(
            _parse_structured_auth_mode(raw_mode)
            for raw_mode in structured["supported_modes"]
            if isinstance(raw_mode, dict)
        )
        if modes:
            primary_mode_id = str(structured.get("primary_mode") or "").strip().lower() or modes[0].id
            primary_definition = next((mode for mode in modes if mode.id == primary_mode_id), modes[0])
            supported_modes: list[str] = []
            for mode in modes:
                runtime_mode = normalize_connector_auth_mode(mode.legacy_alias, resolved_connector_type)
                if mode.selectable and runtime_mode not in supported_modes:
                    supported_modes.append(runtime_mode)
            primary_runtime_mode = normalize_connector_auth_mode(
                primary_definition.legacy_alias,
                resolved_connector_type,
            )
            return ConnectorAuthCapability(
                primary_mode=primary_runtime_mode,
                supported_modes=tuple(supported_modes),
                primary_mode_id=primary_definition.id,
                modes=modes,
            )

    auth_block = config.get("auth") if isinstance(config.get("auth"), dict) else {}
    primary_raw = auth_block.get("primary_mode") or config.get("auth_type")
    raw_modes = auth_block.get("supported_modes")
    if not isinstance(raw_modes, list):
        raw_modes = config.get("auth_modes")

    authored_modes: list[str] = []
    if isinstance(raw_modes, list):
        authored_modes.extend(str(mode) for mode in raw_modes if str(mode).strip())
    if not authored_modes:
        authored_modes.append(str(primary_raw or AUTH_MODE_NONE))

    primary_runtime_mode = normalize_connector_auth_mode(primary_raw, resolved_connector_type)
    mode_definitions: list[ConnectorAuthMode] = []
    supported_modes: list[str] = []
    for raw_mode in authored_modes:
        definition = _legacy_auth_mode_defaults(
            raw_mode,
            connector_type=resolved_connector_type,
            connector_config=config,
        )
        runtime_mode = definition.runtime_mode
        if runtime_mode not in supported_modes:
            mode_definitions.append(definition)
            supported_modes.append(runtime_mode)

    if primary_runtime_mode not in supported_modes:
        primary_definition = _legacy_auth_mode_defaults(
            primary_raw,
            connector_type=resolved_connector_type,
            connector_config=config,
        )
        mode_definitions.insert(0, primary_definition)
        supported_modes.insert(0, primary_runtime_mode)
    primary_definition = next(
        (mode for mode in mode_definitions if mode.runtime_mode == primary_runtime_mode),
        mode_definitions[0],
    )
    return ConnectorAuthCapability(
        primary_mode=primary_runtime_mode,
        supported_modes=tuple(supported_modes),
        primary_mode_id=primary_definition.id,
        modes=tuple(mode_definitions),
    )


def get_connector_availability(connector_config: dict[str, Any] | None) -> ConnectorAvailability:
    """Resolve canonical availability or synthesize it from legacy ``is_ready``."""
    config = connector_config or {}
    raw = config.get("availability")
    if isinstance(raw, dict):
        status = str(raw.get("status") or AVAILABILITY_ENABLED).strip().lower()
        reason = str(raw.get("reason") or "").strip() or None
        return ConnectorAvailability(
            status=status,
            selectable=connector_availability_status_is_selectable(status),
            reason=reason,
        )

    legacy_ready = config.get("is_ready") is not False
    legacy_reason = str(config.get("_note") or "").strip() or None
    return ConnectorAvailability(
        status=AVAILABILITY_ENABLED if legacy_ready else AVAILABILITY_DISABLED_PENDING_HANDLER,
        selectable=legacy_ready,
        reason=legacy_reason if not legacy_ready else None,
    )


def connector_availability_is_ready(connector_config: dict[str, Any] | None) -> bool:
    availability = get_connector_availability(connector_config)
    return availability.selectable


def get_connector_auth_modes(
    connector_config: dict[str, Any] | None,
    *,
    connector_type: str | None = None,
) -> list[str]:
    """Return normalized supported auth modes for router/registry consumers."""
    return list(get_connector_auth_capability(connector_config, connector_type=connector_type).supported_modes)



def get_connector_oauth_refresh_policy(
    connector_config: dict[str, Any] | None,
    *,
    mode: str | None = None,
    connector_type: str | None = None,
) -> str:
    """Resolve the lifecycle policy for one canonical/legacy OAuth mode."""
    capability = get_connector_auth_capability(
        connector_config,
        connector_type=connector_type,
    )
    definition = capability.primary_definition
    candidate = str(mode or "").strip().lower()
    if candidate:
        normalized_candidate = normalize_connector_auth_mode(candidate, connector_type)
        definition = next(
            (
                item
                for item in capability.modes
                if candidate in {item.id, item.legacy_alias}
                or normalized_candidate == item.runtime_mode
            ),
            None,
        )
        if definition is None:
            raise ValueError(f"Connector auth mode {candidate!r} has no refresh_policy contract")
    return normalize_connector_oauth_refresh_policy(definition.refresh_policy)


def get_connector_oauth_token_policy(
    connector_config: dict[str, Any] | None,
    *,
    mode: str | None = None,
    connector_type: str | None = None,
) -> ConnectorOAuthTokenPolicy:
    """Resolve structured OAuth request policy with legacy compatibility fallbacks."""
    config = connector_config or {}
    raw_policy = config.get("oauth_token_policy")
    raw_policy = raw_policy if isinstance(raw_policy, dict) else {}
    raw_callback = raw_policy.get("callback")
    raw_callback = raw_callback if isinstance(raw_callback, dict) else {}
    raw_refresh = raw_policy.get("refresh")
    raw_refresh = raw_refresh if isinstance(raw_refresh, dict) else {}
    refresh_config = config.get("token_refresh_config")
    refresh_config = refresh_config if isinstance(refresh_config, dict) else {}

    callback_auth_method = normalize_connector_oauth_client_auth_method(
        raw_callback.get("client_auth_method")
        if "client_auth_method" in raw_callback
        else config.get("token_request_auth_method")
    )
    callback_encoding = _normalize_connector_oauth_request_encoding(
        raw_callback.get("request_encoding")
        if "request_encoding" in raw_callback
        else config.get("token_request_body_format"),
        allowed=CONNECTOR_OAUTH_CALLBACK_REQUEST_ENCODING_VALUES,
        field="callback request_encoding",
    )
    callback_use_pkce = bool(
        raw_callback.get("use_pkce")
        if "use_pkce" in raw_callback
        else config.get("use_pkce", False)
    )

    legacy_refresh_auth_field = None
    legacy_refresh_auth_value = None
    for field, source in (
        ("token_refresh_config.client_auth_method", refresh_config.get("client_auth_method")),
        ("token_request_auth_method", config.get("token_request_auth_method")),
        ("client_auth_method", config.get("client_auth_method")),
    ):
        if source is not None:
            legacy_refresh_auth_field = field
            legacy_refresh_auth_value = source
            break
    legacy_refresh_auth_authored = legacy_refresh_auth_value is not None
    legacy_refresh_auth_method = normalize_connector_oauth_client_auth_method(
        legacy_refresh_auth_value
    )
    if "client_auth_method" in raw_refresh:
        refresh_auth_method = normalize_connector_oauth_client_auth_method(
            raw_refresh.get("client_auth_method")
        )
        if (
            legacy_refresh_auth_authored
            and refresh_auth_method != legacy_refresh_auth_method
        ):
            raise ValueError(
                f"{legacy_refresh_auth_field} diverges from "
                "oauth_token_policy.refresh.client_auth_method"
            )
    else:
        refresh_auth_method = legacy_refresh_auth_method

    legacy_refresh_encoding = normalize_connector_oauth_refresh_request_encoding(
        refresh_config
    )
    if "request_encoding" in raw_refresh:
        refresh_encoding = _normalize_connector_oauth_request_encoding(
            raw_refresh.get("request_encoding"),
            allowed=CONNECTOR_OAUTH_REFRESH_REQUEST_ENCODING_VALUES,
            field="refresh request_encoding",
            default="",
        )
        if any(field in refresh_config for field in ("request_encoding", "body_format")):
            if refresh_encoding != legacy_refresh_encoding:
                raise ValueError(
                    "oauth_token_policy.refresh.request_encoding diverges from "
                    "token_refresh_config request encoding aliases"
                )
    else:
        refresh_encoding = legacy_refresh_encoding

    legacy_include_client_id_authored = "include_client_id" in refresh_config
    legacy_include_client_id = bool(refresh_config.get("include_client_id", True))
    if "include_client_id" in raw_refresh:
        include_client_id = bool(raw_refresh.get("include_client_id"))
        if (
            legacy_include_client_id_authored
            and include_client_id != legacy_include_client_id
        ):
            raise ValueError(
                "oauth_token_policy.refresh.include_client_id diverges from "
                "token_refresh_config.include_client_id"
            )
    else:
        include_client_id = legacy_include_client_id
    mode_refresh_policy = get_connector_oauth_refresh_policy(
        config,
        mode=mode,
        connector_type=connector_type,
    )
    authored_refresh_policy = normalize_connector_oauth_refresh_policy(
        raw_refresh.get("refresh_token_policy"),
        default=mode_refresh_policy,
    )
    if raw_refresh and authored_refresh_policy != mode_refresh_policy:
        raise ValueError(
            "oauth_token_policy.refresh.refresh_token_policy diverges from auth_capability refresh_policy"
        )

    return ConnectorOAuthTokenPolicy(
        callback=ConnectorOAuthCallbackPolicy(
            client_auth_method=callback_auth_method,
            request_encoding=callback_encoding,
            use_pkce=callback_use_pkce,
        ),
        refresh=ConnectorOAuthRefreshPolicy(
            client_auth_method=refresh_auth_method,
            request_encoding=refresh_encoding,
            include_client_id=include_client_id,
            refresh_token_policy=authored_refresh_policy,
        ),
    )


def connector_supports_auth_mode(
    connector_config: dict[str, Any] | None,
    mode: str | None,
    *,
    connector_type: str | None = None,
) -> bool:
    return get_connector_auth_capability(connector_config, connector_type=connector_type).supports(mode)


def connector_auth_mode_requires_reauth(auth_mode: str | None) -> bool:
    """Whether auth failures should be treated as re-auth required for the mode."""
    return str(auth_mode or "").strip().lower() in _AUTH_MODES_REQUIRE_REAUTH


def connector_auth_mode_supports_refresh(auth_mode: str | None) -> bool:
    """Whether runtime is allowed to attempt token refresh for the mode."""
    return str(auth_mode or "").strip().lower() in {AUTH_MODE_OAUTH2, AUTH_MODE_OAUTH2_DEVICE}



def get_connector_credential_fields(
    connector_config: dict[str, Any] | None,
) -> tuple[dict[str, Any], ...]:
    """Return manifest-authored generic credential descriptors.

    ``metadata.credential_fields`` is the descriptor authority for typed direct
    credential modes. The compiler validates each mode's exact shape; runtime
    consumers intentionally do not synthesize generic ``client_id``/``client_secret``
    fields.
    """
    config = connector_config or {}
    metadata = config.get("metadata")
    raw_fields = metadata.get("credential_fields") if isinstance(metadata, dict) else None
    if not isinstance(raw_fields, list):
        return ()
    return tuple(dict(field) for field in raw_fields if isinstance(field, dict))


def get_connector_credential_env_pair(
    connector_config: dict[str, Any] | None,
    *,
    allow_legacy_fields: bool = True,
) -> tuple[str | None, str | None]:
    """Resolve two credential env keys.

    Static credential pairs derive their env projection from the two manifest
    ``metadata.credential_fields`` descriptors. OAuth2/AK-SK definitions retain
    the legacy top-level env fields until a separate migration.
    """
    config = connector_config or {}
    credential_fields = get_connector_credential_fields(config)
    if len(credential_fields) == 2:
        first_env = str(credential_fields[0].get("env") or "").strip() or None
        second_env = str(credential_fields[1].get("env") or "").strip() or None
        return first_env, second_env

    if not allow_legacy_fields:
        return None, None

    client_id_env = str(config.get("client_id_env") or config.get("access_key_env") or "").strip() or None
    client_secret_env = (
        str(config.get("client_secret_env") or config.get("secret_key_env") or "").strip() or None
    )
    return client_id_env, client_secret_env


def build_connector_readiness(
    *,
    catalog_valid: bool = True,
    configuration_ready: bool = True,
    auth_ready: bool | None = None,
    runtime_ready: bool | None = None,
    tools_ready: bool | None = None,
    provider_ready: bool | None = None,
    next_actions: list[str] | tuple[str, ...] | None = None,
    warnings: list[str] | tuple[str, ...] | None = None,
) -> ConnectorReadiness:
    checks: dict[str, str] = {
        READINESS_STAGE_CATALOG: "passed" if catalog_valid else "failed",
        READINESS_STAGE_CONFIGURATION: "passed" if configuration_ready else "failed",
        READINESS_STAGE_AUTH: _readiness_check_value(auth_ready),
        READINESS_STAGE_RUNTIME: _readiness_check_value(runtime_ready),
        READINESS_STAGE_TOOLS: _readiness_check_value(tools_ready),
        READINESS_STAGE_PROVIDER: _readiness_check_value(provider_ready),
    }

    ordered_stages = (
        READINESS_STAGE_CATALOG,
        READINESS_STAGE_CONFIGURATION,
        READINESS_STAGE_AUTH,
        READINESS_STAGE_RUNTIME,
        READINESS_STAGE_TOOLS,
        READINESS_STAGE_PROVIDER,
    )
    failed_stage = next((stage for stage in ordered_stages if checks[stage] == "failed"), None)
    ready = failed_stage is None and catalog_valid and configuration_ready
    stage = failed_stage or READINESS_STAGE_READY

    return ConnectorReadiness(
        ready=ready,
        stage=stage,
        checks=checks,
        next_actions=tuple(str(item) for item in (next_actions or ()) if str(item).strip()),
        warnings=tuple(str(item) for item in (warnings or ()) if str(item).strip()),
    )


def _readiness_check_value(value: bool | None) -> str:
    if value is None:
        return "not_checked"
    return "passed" if value else "failed"


def normalize_connector_status(
    raw_status: str | None,
    *,
    is_connected: bool,
    is_ready: bool,
    auth_mode: str | None,
) -> str:
    """Normalize connector status into a single UI/runtime contract."""
    normalized = str(raw_status or "").strip().lower()

    if not is_ready and not is_connected:
        return STATUS_INVALID_CONFIG

    if is_connected:
        if normalized in {"", "connected", "ok", "active"}:
            return STATUS_CONNECTED
        if normalized in _RAW_PENDING_STATES:
            return STATUS_PENDING
        if normalized in _RAW_EXPIRED_STATES:
            return STATUS_EXPIRED
        if normalized in _RAW_ERROR_STATES:
            if connector_auth_mode_requires_reauth(auth_mode):
                return STATUS_REAUTH_REQUIRED
            return STATUS_ERROR
        return normalized or STATUS_CONNECTED

    if normalized in _RAW_PENDING_STATES:
        return STATUS_PENDING
    if normalized in _RAW_EXPIRED_STATES:
        return STATUS_EXPIRED
    if normalized in _RAW_ERROR_STATES:
        if connector_auth_mode_requires_reauth(auth_mode):
            return STATUS_REAUTH_REQUIRED
        return STATUS_ERROR

    return STATUS_DISCONNECTED
