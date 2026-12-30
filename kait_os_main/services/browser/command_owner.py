"""Exact-owner routing, envelope, and authenticated transport for browser commands."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, is_dataclass
from uuid import UUID, uuid4

from redis.exceptions import RedisError

from kait_os_main.contracts.browser import resolve_browser_command_transport_timeout_seconds
from kait_os_main.core.runtime.ports.eventing import get_arq_pool
from kait_os_main.core.viewport.manager import (
    RemoteViewportOwnerRoutingError,
    ViewportOwnerRoutingMetadata,
    resolve_local_viewport_owner_routing_metadata,
    resolve_viewport_control_plane_routing_metadata,
)
from kait_os_main.services.execution.session_runnable_slot import SessionRunnableSlotReceipt
from kait_os_main.services.system.redis_pool import RedisUnavailableError

logger = logging.getLogger(__name__)

BROWSER_COMMAND_ENVELOPE_CONTRACT_VERSION = 1
BROWSER_COMMAND_INTERNAL_MARKER_KEY = "_browser_command_owner_local"
BROWSER_COMMAND_INTERNAL_ROUTE_VALUE = "owner_rpc_v1"
BROWSER_COMMAND_CONFIG_CONTEXT_KEY = "browser_config"
BROWSER_COMMAND_ROUTE_PATH = "/browser-command"
BROWSER_COMMAND_TOKEN_HEADER = "X-KAIT-Browser-Command-Token"
BROWSER_COMMAND_OWNER_SIGNING_KEY_ENV = "KAIT_BROWSER_COMMAND_OWNER_SIGNING_KEY"

_TOKEN_VERSION = 1
_TOKEN_TTL_SECONDS = 30
_TOKEN_CLOCK_SKEW_SECONDS = 5

BROWSER_COMMAND_ARG_NAMES: tuple[str, ...] = (
    "action",
    "session_id",
    "browser_action_id",
    "viewport_id",
    "browser_session_id",
    "surface_session_id",
    "url",
    "ref",
    "target",
    "format",
    "interactive",
    "compact",
    "depth",
    "max_chars",
    "refs_mode",
    "request",
    "steps",
    "kind",
    "limit",
    "x",
    "y",
    "coordinate_space",
    "basis_frame_id",
    "view",
    "columns",
    "tile_height",
    "max_tiles",
    "max_height",
    "button",
    "text",
    "key",
    "value",
    "mode",
    "preset",
    "width",
    "height",
    "storage_key",
    "tab",
    "target_id",
    "values",
    "sources",
    "fields",
    "modifiers",
    "delta_x",
    "delta_y",
    "time_ms",
    "selector",
    "text_gone",
    "timeout_ms",
    "fn",
    "script",
    "repeat",
    "hold_ms",
    "include_screenshot",
    "options",
    "action_params",
    "runtime",
    "browser",
    "runtime_mode",
    "cdp_url",
    "profile",
    "isolated_profile",
    "headed",
    "use_cloud",
    "cloud_timeout",
    "cloud_proxy_country_code",
    "cloud_profile_id",
    "stealth",
    "recording",
    "command",
    "command_params",
    "owner_profile_id",
    "owner_id",
    "bound_ai_id",
    "allow_script_execution",
    "require_visible_attachment",
    "allow_implicit_session",
    "include_scope_diagnostics",
    "include_full_url",
    "max_url_chars",
    "include_pre_action_verification",
    "response_mode",
)

_BROWSER_COMMAND_SCOPE_CONTEXT_KEYS: tuple[str, ...] = (
    "user_id",
    "owner_id",
    "owner_profile_id",
    "ownerProfileId",
    "bound_ai_id",
    "bound_ai_instance_id",
    "ai_instance_id",
    "target_ai_id",
    "semantic_owner_id",
    "semanticOwnerId",
    "operator_ai_id",
    "spatial_mode",
    "authority_profile",
    "authority_owner_kind",
    "handoff_policy",
    "interrupt_policy",
    "browser_workspace_id",
    "world_session_id",
    "session_id",
    "chat_session_id",
    "conversation_id",
    "storage_namespace",
    "namespace",
)
_BROWSER_COMMAND_WAKE_CONTEXT_KEYS: tuple[str, ...] = (
    "execution_id",
    "current_execution_id",
    "tool_call_id",
    "tool_name",
    "processor_id",
    "session_id",
    "ai_instance_id",
    "user_id",
)
BROWSER_COMMAND_CONTEXT_KEYS: tuple[str, ...] = tuple(
    dict.fromkeys(_BROWSER_COMMAND_SCOPE_CONTEXT_KEYS + _BROWSER_COMMAND_WAKE_CONTEXT_KEYS)
)
_BROWSER_COMMAND_RESOLVED_SCOPE_FIELDS: tuple[str, ...] = (
    "user_id",
    "semantic_owner_id",
    "operator_ai_id",
    "handoff_policy",
    "interrupt_policy",
    "owner_profile_id",
    "bound_ai_id",
    "browser_workspace_id",
)
_SCOPE_ID_KEYS: tuple[str, ...] = (
    "browser_workspace_id",
    "world_session_id",
    "session_id",
    "chat_session_id",
    "conversation_id",
    "storage_namespace",
    "namespace",
)
_MAX_ENVELOPE_DEPTH = 8
_MAX_ENVELOPE_NODES = 20_000
_MAX_ENVELOPE_STRING_CHARS = 2_000_000
_MAX_EXTRA_PARAM_KEYS = 64


class BrowserCommandEnvelopeError(ValueError):
    error_code = "browser_command_envelope_invalid"


class BrowserCommandOwnerError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_code: str = "browser_command_owner_unavailable",
        detail: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.detail = dict(detail or {})


@dataclass(frozen=True, slots=True)
class BrowserCommandOwnerRouteDenial:
    error_code: str
    message: str
    api_base_url: str = ""
    runtime_instance_id: str = "unavailable"


@dataclass(frozen=True, slots=True)
class BrowserCommandRequest:
    command: dict[str, object]
    extra_params: dict[str, object]
    context: dict[str, object]
    config: dict[str, object] | None
    upload_sources: tuple[str, ...] = ()
    login_slot: SessionRunnableSlotReceipt | None = None


@dataclass(frozen=True, slots=True)
class BrowserCommandTransportPrincipal:
    user_id: str
    bound_ai_id: str
    owner_profile_id: str
    scope_kind: str
    scope_id: str
    request_id: str


@dataclass(slots=True)
class _JsonSafeBudget:
    nodes: int = 0


def is_browser_command_owner_local(context: Mapping[str, object] | None) -> bool:
    return bool(
        isinstance(context, Mapping)
        and context.get(BROWSER_COMMAND_INTERNAL_MARKER_KEY) == BROWSER_COMMAND_INTERNAL_ROUTE_VALUE
    )


def _routing_denial(reason: str) -> BrowserCommandOwnerRouteDenial:
    return BrowserCommandOwnerRouteDenial(
        error_code="browser_command_owner_routing_invalid",
        message=f"Browser command owner routing is unavailable: {reason}",
    )


def resolve_browser_command_owner_route(
) -> ViewportOwnerRoutingMetadata | BrowserCommandOwnerRouteDenial | None:
    process_name = str(os.getenv("KAIT_PROCESS_NAME") or "").strip().lower()
    control_present = bool(
        os.getenv("KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL")
        or os.getenv("KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID")
    )
    local_present = bool(
        os.getenv("KAIT_VIEWPORT_OWNER_API_BASE_URL") or os.getenv("KAIT_RUNTIME_INSTANCE_ID")
    )
    if local_present and not control_present:
        try:
            resolve_local_viewport_owner_routing_metadata()
        except RemoteViewportOwnerRoutingError:
            return _routing_denial("local owner metadata is missing or malformed")
        return None if process_name in {"", "backend"} else _routing_denial(
            "non-owner process cannot claim the local owner route"
        )
    try:
        owner_route = resolve_viewport_control_plane_routing_metadata()
    except RemoteViewportOwnerRoutingError:
        if control_present:
            return _routing_denial("control-plane metadata is missing or malformed")
        if local_present:
            try:
                resolve_local_viewport_owner_routing_metadata()
            except RemoteViewportOwnerRoutingError:
                return _routing_denial("local owner metadata is missing or malformed")
            return None if process_name in {"", "backend"} else _routing_denial(
                "non-owner process cannot claim the local owner route"
            )
        return None if process_name in {"", "backend"} else _routing_denial(
            "non-owner process has no exact control-plane route"
        )
    try:
        local_route = resolve_local_viewport_owner_routing_metadata()
    except RemoteViewportOwnerRoutingError:
        return _routing_denial("local owner metadata is missing or malformed") if (
            process_name == "backend" or local_present
        ) else owner_route
    if secrets.compare_digest(local_route.runtime_instance_id, owner_route.runtime_instance_id):
        return None
    return owner_route


def _json_safe(value: object, *, field: str, depth: int, budget: _JsonSafeBudget) -> object:
    budget.nodes += 1
    if budget.nodes > _MAX_ENVELOPE_NODES:
        raise BrowserCommandEnvelopeError("Browser command envelope is too large")
    if depth > _MAX_ENVELOPE_DEPTH:
        raise BrowserCommandEnvelopeError(f"Browser command field '{field}' is nested too deeply")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise BrowserCommandEnvelopeError(f"Browser command field '{field}' is not finite")
        return value
    if isinstance(value, str):
        if len(value) > _MAX_ENVELOPE_STRING_CHARS:
            raise BrowserCommandEnvelopeError(f"Browser command field '{field}' exceeds the text budget")
        return value
    if isinstance(value, (list, tuple)):
        return [
            _json_safe(item, field=f"{field}[{index}]", depth=depth + 1, budget=budget)
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for raw_key, item in value.items():
            if not isinstance(raw_key, str):
                raise BrowserCommandEnvelopeError(
                    f"Browser command field '{field}' must use string keys"
                )
            normalized[raw_key] = _json_safe(
                item, field=f"{field}.{raw_key}", depth=depth + 1, budget=budget
            )
        return normalized
    raise BrowserCommandEnvelopeError(
        f"Browser command field '{field}' carries a non-JSON runtime object ({type(value).__name__})"
    )


def json_safe_browser_command_value(value: object, *, field: str) -> object:
    return _json_safe(value, field=field, depth=0, budget=_JsonSafeBudget())


def browser_connector_config_snapshot(config: object) -> dict[str, object]:
    if isinstance(config, Mapping):
        raw: object = dict(config)
    elif is_dataclass(config) and not isinstance(config, type):
        raw = asdict(config)
    else:
        raise BrowserCommandEnvelopeError("Browser connector config snapshot requires a config object")
    normalized = json_safe_browser_command_value(raw, field="config")
    if not isinstance(normalized, dict):
        raise BrowserCommandEnvelopeError("Browser connector config snapshot must be an object")
    return normalized


def _projected_command_args(
    command_args: Mapping[str, object] | None,
) -> tuple[dict[str, object], dict[str, object]]:
    allowed = set(BROWSER_COMMAND_ARG_NAMES)
    command: dict[str, object] = {}
    extra: dict[str, object] = {}
    for name, value in (command_args or {}).items():
        if value is None:
            continue
        if name in allowed:
            command[name] = json_safe_browser_command_value(value, field=f"command.{name}")
        elif isinstance(name, str) and name.isidentifier() and not name.startswith("_"):
            extra[name] = json_safe_browser_command_value(value, field=f"extra_params.{name}")
        else:
            raise BrowserCommandEnvelopeError(f"Browser command argument '{name}' is not addressable")
    if len(extra) > _MAX_EXTRA_PARAM_KEYS:
        raise BrowserCommandEnvelopeError("Browser command carries too many adaptive parameters")
    return command, extra


def _projected_context(
    context: Mapping[str, object] | None,
    *,
    scope: object | None,
) -> dict[str, object]:
    projected: dict[str, object] = {}
    source = context if isinstance(context, Mapping) else {}
    for key in BROWSER_COMMAND_CONTEXT_KEYS:
        value = source.get(key)
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            projected[key] = json_safe_browser_command_value(value, field=f"context.{key}")
        else:
            text = str(value).strip()
            if text:
                projected[key] = text
    if scope is not None:
        for field_name in _BROWSER_COMMAND_RESOLVED_SCOPE_FIELDS:
            value = getattr(scope, field_name, None)
            if value not in (None, ""):
                projected[field_name] = str(value)
    return projected


def build_browser_command_envelope(
    *,
    command_args: Mapping[str, object] | None,
    context: Mapping[str, object] | None,
    scope: object | None = None,
    config: object | None = None,
    upload_sources: tuple[str, ...] = (),
    login_slot: SessionRunnableSlotReceipt | None = None,
) -> dict[str, object]:
    command, extra_params = _projected_command_args(command_args)
    envelope: dict[str, object] = {
        "contract_version": BROWSER_COMMAND_ENVELOPE_CONTRACT_VERSION,
        "command": command,
        "context": _projected_context(context, scope=scope),
    }
    if extra_params:
        envelope["extra_params"] = extra_params
    if config is not None:
        envelope["config"] = browser_connector_config_snapshot(config)
    if upload_sources:
        envelope["upload_sources"] = list(upload_sources)
    if login_slot is not None:
        envelope["login_slot"] = _encode_login_slot(login_slot)
    return envelope


def _encode_login_slot(slot: SessionRunnableSlotReceipt) -> list[object]:
    return [str(slot.user_id), str(slot.session_id), str(slot.ai_instance_id), str(slot.execution_id),
            slot.lease_owner, slot.process_generation, slot.owner_epoch]


def _decode_login_slot(value: object) -> SessionRunnableSlotReceipt | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 7:
        raise BrowserCommandEnvelopeError("Invalid protected browser slot")
    user, session, ai, execution, lease, generation, epoch = value
    if (any(type(item) is not str or len(item) != 36 for item in (user, session, ai, execution, generation))
            or type(lease) is not str or not 0 < len(lease) <= 256 or type(epoch) is not int or epoch < 1):
        raise BrowserCommandEnvelopeError("Invalid protected browser slot")
    try:
        ids = tuple(UUID(item) for item in (user, session, ai, execution, generation))
        if not all(item.int for item in ids):
            raise ValueError
    except ValueError as exc:
        raise BrowserCommandEnvelopeError("Invalid protected browser slot") from exc
    return SessionRunnableSlotReceipt(*ids[:4], lease, str(ids[4]), epoch)


def parse_browser_command_envelope(payload: object) -> BrowserCommandRequest:
    if not isinstance(payload, Mapping):
        raise BrowserCommandEnvelopeError("Browser command envelope must be an object")
    version = payload.get("contract_version")
    if version is not None:
        try:
            parsed_version = int(version)
        except (TypeError, ValueError) as exc:
            raise BrowserCommandEnvelopeError("Browser command envelope version is invalid") from exc
        if parsed_version != BROWSER_COMMAND_ENVELOPE_CONTRACT_VERSION:
            raise BrowserCommandEnvelopeError(
                f"Unsupported browser command envelope version {version!r}"
            )
    raw_command = payload.get("command")
    if not isinstance(raw_command, Mapping):
        raise BrowserCommandEnvelopeError("Browser command envelope requires a command object")
    command, command_extra = _projected_command_args(raw_command)
    if command_extra:
        raise BrowserCommandEnvelopeError(
            "Browser command envelope command accepts allowlisted arguments only"
        )
    if not str(command.get("action") or "").strip():
        raise BrowserCommandEnvelopeError("Browser command envelope requires an action")

    raw_extra = payload.get("extra_params")
    extra_params: dict[str, object] = {}
    if raw_extra is not None:
        if not isinstance(raw_extra, Mapping):
            raise BrowserCommandEnvelopeError("Browser command extra_params must be an object")
        for name, value in raw_extra.items():
            if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
                raise BrowserCommandEnvelopeError(
                    f"Browser command extra parameter '{name}' is not addressable"
                )
            if name in BROWSER_COMMAND_ARG_NAMES:
                raise BrowserCommandEnvelopeError(
                    f"Browser command extra parameter '{name}' duplicates a public argument"
                )
            extra_params[name] = json_safe_browser_command_value(
                value, field=f"extra_params.{name}"
            )
        if len(extra_params) > _MAX_EXTRA_PARAM_KEYS:
            raise BrowserCommandEnvelopeError("Browser command carries too many adaptive parameters")

    raw_context = payload.get("context")
    if raw_context is not None and not isinstance(raw_context, Mapping):
        raise BrowserCommandEnvelopeError("Browser command context must be an object")
    context: dict[str, object] = {}
    for key, value in (raw_context or {}).items():
        if key not in BROWSER_COMMAND_CONTEXT_KEYS:
            raise BrowserCommandEnvelopeError(f"Browser command context key '{key}' is not projectable")
        if value is not None:
            if not isinstance(value, (str, int, float, bool)):
                raise BrowserCommandEnvelopeError(
                    f"Browser command context key '{key}' must be a scalar"
                )
            context[key] = value

    raw_config = payload.get("config")
    if raw_config is not None and not isinstance(raw_config, Mapping):
        raise BrowserCommandEnvelopeError("Browser command config must be an object")
    config = browser_connector_config_snapshot(raw_config) if raw_config is not None else None
    from pathlib import Path

    raw_sources = payload.get("upload_sources", [])
    if not isinstance(raw_sources, list) or len(raw_sources) > 100 or any(
        not isinstance(source, str) or not source or not Path(source).is_absolute()
        for source in raw_sources
    ):
        raise BrowserCommandEnvelopeError("Browser command upload admission paths are invalid")
    from kait_os_main.services.browser.form_controls import iter_upload_source_claims

    claims = set(iter_upload_source_claims({**command, **extra_params}))
    if not set(raw_sources).issubset(claims):
        raise BrowserCommandEnvelopeError("Browser command upload admission does not match its sources")
    login_slot = _decode_login_slot(payload.get("login_slot"))
    return BrowserCommandRequest(command, extra_params, context, config, tuple(raw_sources), login_slot)


def canonical_browser_command_envelope(request: BrowserCommandRequest) -> dict[str, object]:
    return {
        "contract_version": BROWSER_COMMAND_ENVELOPE_CONTRACT_VERSION,
        "command": dict(request.command),
        "extra_params": dict(request.extra_params),
        "context": dict(request.context),
        "config": dict(request.config) if request.config is not None else None,
        **({"upload_sources": list(request.upload_sources)} if request.upload_sources else {}),
        **({"login_slot": _encode_login_slot(request.login_slot)} if request.login_slot else {}),
    }


def build_owner_command_context(request: BrowserCommandRequest) -> dict[str, object]:
    """Reconstruct only after transport verification (including replay claim)."""
    context = dict(request.context)
    if request.upload_sources:
        from kait_os_main.services.browser.form_controls import BrowserUploadAdmission

        context["_browser_upload_admission"] = BrowserUploadAdmission(
            user_id=str(context.get("user_id") or ""), sources=request.upload_sources,
        )
    if request.config is not None:
        context[BROWSER_COMMAND_CONFIG_CONTEXT_KEY] = dict(request.config)
    context[BROWSER_COMMAND_INTERNAL_MARKER_KEY] = BROWSER_COMMAND_INTERNAL_ROUTE_VALUE
    return context


def _required_text(value: object, *, field: str) -> str:
    normalized = str(value).strip() if value is not None else ""
    if not normalized:
        raise BrowserCommandOwnerError(
            f"Browser command credential requires {field}",
            error_code="browser_command_token_invalid",
            detail={"field": field},
        )
    return normalized


def _principal_from_request(
    request: BrowserCommandRequest,
    *,
    request_id: str,
) -> BrowserCommandTransportPrincipal:
    context = request.context
    user_id = _required_text(context.get("user_id"), field="context.user_id")
    bound_ai_id = _required_text(context.get("bound_ai_id"), field="context.bound_ai_id")
    owner_profile_id = _required_text(
        context.get("owner_profile_id"), field="context.owner_profile_id"
    )
    scope_kind = ""
    scope_id = ""
    for candidate in _SCOPE_ID_KEYS:
        value = str(context.get(candidate) or "").strip()
        if value:
            scope_kind, scope_id = candidate, value
            break
    if not scope_id:
        raise BrowserCommandOwnerError(
            "Browser command credential requires canonical operation scope",
            error_code="browser_command_token_scope_missing",
        )
    return BrowserCommandTransportPrincipal(
        user_id=user_id,
        bound_ai_id=bound_ai_id,
        owner_profile_id=owner_profile_id,
        scope_kind=scope_kind,
        scope_id=scope_id,
        request_id=request_id,
    )


def _signing_key() -> bytes:
    raw = str(os.getenv(BROWSER_COMMAND_OWNER_SIGNING_KEY_ENV) or "").strip()
    encoded = raw.encode("utf-8")
    shared_secret = str(os.getenv("SECRET_KEY") or "").strip()
    if (
        len(encoded) < 32
        or raw.lower().startswith("change_me")
        or (shared_secret and secrets.compare_digest(raw, shared_secret))
    ):
        raise BrowserCommandOwnerError(
            "Browser command owner credential is not configured",
            error_code="browser_command_owner_credential_unconfigured",
        )
    return encoded


def _canonical_digest(request: BrowserCommandRequest) -> str:
    raw = json.dumps(
        canonical_browser_command_envelope(request),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _encode_token_payload(payload: Mapping[str, object]) -> str:
    raw = json.dumps(
        dict(payload), sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_token_payload(encoded: str) -> dict[str, object]:
    try:
        padding = "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded + padding).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrowserCommandOwnerError(
            "Browser command credential is malformed",
            error_code="browser_command_token_invalid",
        ) from exc
    if not isinstance(payload, dict):
        raise BrowserCommandOwnerError(
            "Browser command credential is malformed",
            error_code="browser_command_token_invalid",
        )
    return payload


def build_browser_command_token(
    *,
    route: ViewportOwnerRoutingMetadata,
    envelope: Mapping[str, object],
) -> str:
    request = parse_browser_command_envelope(envelope)
    request_id = uuid4().hex
    principal = _principal_from_request(request, request_id=request_id)
    issued_at = int(time.time())
    payload: dict[str, object] = {
        "v": _TOKEN_VERSION,
        "aud": route.runtime_instance_id,
        "uid": principal.user_id,
        "aid": principal.bound_ai_id,
        "oid": principal.owner_profile_id,
        "sk": principal.scope_kind,
        "sid": principal.scope_id,
        "rid": request_id,
        "iat": issued_at,
        "exp": issued_at + _TOKEN_TTL_SECONDS,
        "dig": _canonical_digest(request),
    }
    encoded = _encode_token_payload(payload)
    signature = hmac.new(_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def _token_int(payload: Mapping[str, object], field: str) -> int:
    value = payload.get(field)
    if isinstance(value, bool):
        raise BrowserCommandOwnerError(
            "Browser command credential time is invalid",
            error_code="browser_command_token_invalid",
            detail={"field": field},
        )
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise BrowserCommandOwnerError(
            "Browser command credential time is invalid",
            error_code="browser_command_token_invalid",
            detail={"field": field},
        ) from exc


async def _claim_request_id(request_id: str, *, expires_at: int, now: int) -> None:
    replay_key = f"kait:browser-command:request:{request_id}:claimed"
    ttl_seconds = max(1, expires_at - now)
    try:
        redis = await get_arq_pool()
        claimed = await redis.set(replay_key, "consumed", ex=ttl_seconds, nx=True)
    except (RedisUnavailableError, RedisError, OSError, TimeoutError) as exc:
        raise BrowserCommandOwnerError(
            "Browser command replay protection is unavailable",
            error_code="browser_command_replay_store_unavailable",
        ) from exc
    if not claimed:
        raise BrowserCommandOwnerError(
            "Browser command credential was already consumed",
            error_code="browser_command_token_replayed",
        )


async def verify_browser_command_token(
    *,
    headers: Mapping[str, str],
    request: BrowserCommandRequest,
    local_runtime_instance_id: str,
) -> BrowserCommandTransportPrincipal:
    token = _required_text(headers.get(BROWSER_COMMAND_TOKEN_HEADER), field=BROWSER_COMMAND_TOKEN_HEADER)
    try:
        encoded, supplied_signature = token.split(".", 1)
    except ValueError as exc:
        raise BrowserCommandOwnerError(
            "Browser command credential is malformed",
            error_code="browser_command_token_invalid",
        ) from exc
    expected_signature = hmac.new(
        _signing_key(), encoded.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not secrets.compare_digest(supplied_signature, expected_signature):
        raise BrowserCommandOwnerError(
            "Browser command credential is invalid",
            error_code="browser_command_token_invalid",
        )

    payload = _decode_token_payload(encoded)
    required_fields = {"v", "aud", "uid", "aid", "oid", "sk", "sid", "rid", "iat", "exp", "dig"}
    if set(payload) != required_fields or _token_int(payload, "v") != _TOKEN_VERSION:
        raise BrowserCommandOwnerError(
            "Browser command credential contract is invalid",
            error_code="browser_command_token_invalid",
        )
    audience = _required_text(payload.get("aud"), field="audience")
    if not secrets.compare_digest(audience, local_runtime_instance_id):
        raise BrowserCommandOwnerError(
            "Browser command credential targeted a different owner",
            error_code="browser_command_token_audience_mismatch",
        )

    now = int(time.time())
    issued_at = _token_int(payload, "iat")
    expires_at = _token_int(payload, "exp")
    if (
        issued_at > now + _TOKEN_CLOCK_SKEW_SECONDS
        or expires_at <= now
        or expires_at <= issued_at
        or expires_at - issued_at > _TOKEN_TTL_SECONDS
    ):
        raise BrowserCommandOwnerError(
            "Browser command credential is expired or not yet valid",
            error_code="browser_command_token_expired",
        )

    request_id = _required_text(payload.get("rid"), field="request_id")
    expected = _principal_from_request(request, request_id=request_id)
    actual = BrowserCommandTransportPrincipal(
        user_id=_required_text(payload.get("uid"), field="user_id"),
        bound_ai_id=_required_text(payload.get("aid"), field="bound_ai_id"),
        owner_profile_id=_required_text(payload.get("oid"), field="owner_profile_id"),
        scope_kind=_required_text(payload.get("sk"), field="scope_kind"),
        scope_id=_required_text(payload.get("sid"), field="scope_id"),
        request_id=request_id,
    )
    if actual != expected:
        raise BrowserCommandOwnerError(
            "Browser command credential does not match the envelope scope",
            error_code="browser_command_token_scope_mismatch",
        )
    supplied_digest = _required_text(payload.get("dig"), field="command_digest")
    if not secrets.compare_digest(supplied_digest, _canonical_digest(request)):
        raise BrowserCommandOwnerError(
            "Browser command credential does not match the command envelope",
            error_code="browser_command_token_body_mismatch",
        )
    await _claim_request_id(request_id, expires_at=expires_at, now=now)
    return actual


async def _send_owner_request(
    client: object,
    method: str,
    url: str,
    request_kwargs: Mapping[str, object],
) -> object:
    request_method = getattr(client, "request", None)
    if callable(request_method):
        return await request_method(method, url, **dict(request_kwargs))
    method_handler = getattr(client, method.lower(), None)
    if not callable(method_handler):
        raise AttributeError(f"HTTP client does not support {method}")
    return await method_handler(url, **dict(request_kwargs))


def _owner_failure_detail(response: object) -> tuple[str, str, dict[str, object]]:
    status_code = int(getattr(response, "status_code", 0) or 0)
    payload: object = None
    try:
        response_json = getattr(response, "json")
        payload = response_json()
    except (AttributeError, TypeError, ValueError):
        payload = None
    detail = payload.get("detail") if isinstance(payload, Mapping) else None
    detail_payload = dict(detail) if isinstance(detail, Mapping) else {}
    message = (
        detail
        if isinstance(detail, str)
        else detail_payload.get("message")
        or detail_payload.get("error")
        or f"Browser command owner returned HTTP {status_code}"
    )
    error_code = str(detail_payload.get("error_code") or "browser_command_owner_rejected")
    return str(message), error_code, {"status_code": status_code, **detail_payload}


def _reported_owner_instance_id(response: object) -> str | None:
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


async def execute_browser_command_on_owner(
    *,
    route: ViewportOwnerRoutingMetadata | BrowserCommandOwnerRouteDenial,
    envelope: Mapping[str, object],
    client: object | None = None,
) -> dict[str, object]:
    if isinstance(route, BrowserCommandOwnerRouteDenial):
        raise BrowserCommandOwnerError(
            route.message, error_code=route.error_code, detail={"safe_retry": False}
        )

    import httpx

    timeout = resolve_browser_command_transport_timeout_seconds(envelope.get("command"))

    async def post(active_route: ViewportOwnerRoutingMetadata, http_client: object) -> object:
        return await _send_owner_request(
            http_client,
            "POST",
            f"{active_route.api_base_url}{BROWSER_COMMAND_ROUTE_PATH}",
            {
                "json": dict(envelope),
                "headers": {
                    BROWSER_COMMAND_TOKEN_HEADER: build_browser_command_token(
                        route=active_route, envelope=envelope
                    )
                },
            },
        )

    async def run(http_client: object) -> object:
        response = await post(route, http_client)
        if int(getattr(response, "status_code", 200) or 200) != 421:
            return response
        reported_instance_id = _reported_owner_instance_id(response)
        if reported_instance_id and reported_instance_id != route.runtime_instance_id:
            reported_route = ViewportOwnerRoutingMetadata(
                api_base_url=route.api_base_url,
                runtime_instance_id=reported_instance_id,
            )
            logger.info(
                "[BrowserCommand] Owner reported its current instance identity; retargeting "
                "(old=%s, current=%s)",
                route.runtime_instance_id,
                reported_instance_id,
            )
            return await post(reported_route, http_client)
        try:
            current_route = resolve_viewport_control_plane_routing_metadata()
        except RemoteViewportOwnerRoutingError:
            return response
        if (
            current_route.api_base_url != route.api_base_url
            or current_route.runtime_instance_id == route.runtime_instance_id
        ):
            return response
        logger.info(
            "[BrowserCommand] Refreshing stale owner instance identity (old=%s, current=%s)",
            route.runtime_instance_id,
            current_route.runtime_instance_id,
        )
        return await post(current_route, http_client)

    try:
        if client is not None:
            response = await run(client)
        else:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as http_client:
                response = await run(http_client)
    except httpx.TimeoutException as exc:
        raise BrowserCommandOwnerError(
            "Browser command owner did not answer within the bounded transport deadline",
            error_code="browser_command_owner_timeout",
            detail={"transport_timeout_seconds": timeout},
        ) from exc
    except httpx.HTTPError as exc:
        raise BrowserCommandOwnerError(
            "Browser command owner transport failed",
            error_code="browser_command_owner_unreachable",
        ) from exc

    status_code = int(getattr(response, "status_code", 200) or 200)
    if status_code >= 400:
        message, error_code, detail = _owner_failure_detail(response)
        raise BrowserCommandOwnerError(message, error_code=error_code, detail=detail)
    try:
        response_json = getattr(response, "json")
        payload = response_json()
    except (AttributeError, TypeError, ValueError) as exc:
        raise BrowserCommandOwnerError(
            "Browser command owner returned an unreadable response",
            error_code="browser_command_owner_invalid_response",
        ) from exc
    result = payload.get("result") if isinstance(payload, Mapping) else None
    if not isinstance(result, Mapping):
        raise BrowserCommandOwnerError(
            "Browser command owner returned an invalid command result",
            error_code="browser_command_owner_invalid_response",
            detail={"status_code": status_code},
        )
    return dict(result)


__all__ = [
    "BROWSER_COMMAND_ARG_NAMES",
    "BROWSER_COMMAND_CONFIG_CONTEXT_KEY",
    "BROWSER_COMMAND_CONTEXT_KEYS",
    "BROWSER_COMMAND_ENVELOPE_CONTRACT_VERSION",
    "BROWSER_COMMAND_INTERNAL_MARKER_KEY",
    "BROWSER_COMMAND_INTERNAL_ROUTE_VALUE",
    "BROWSER_COMMAND_OWNER_SIGNING_KEY_ENV",
    "BROWSER_COMMAND_ROUTE_PATH",
    "BROWSER_COMMAND_TOKEN_HEADER",
    "BrowserCommandEnvelopeError",
    "BrowserCommandOwnerError",
    "BrowserCommandOwnerRouteDenial",
    "BrowserCommandRequest",
    "BrowserCommandTransportPrincipal",
    "browser_connector_config_snapshot",
    "build_browser_command_envelope",
    "build_browser_command_token",
    "build_owner_command_context",
    "canonical_browser_command_envelope",
    "execute_browser_command_on_owner",
    "is_browser_command_owner_local",
    "json_safe_browser_command_value",
    "parse_browser_command_envelope",
    "resolve_browser_command_owner_route",
    "verify_browser_command_token",
]
