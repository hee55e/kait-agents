"""Connector Configuration API - 사용자별 커넥터 자격 증명 설정"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.common.state_emitter import StateEmitter, get_global_channel
from kait_os_main.core.security.encryption import SecretEncryption
from kait_os_main.crud.user import crud_user_executor_config
from kait_os_main.db_models.database import get_db
from kait_os_main.schemas.user import User
from kait_os_main.services.connector_auth_runtime import (
    AUTH_MODE_COUPANG_HMAC,
    AUTH_MODE_STATIC_CREDENTIAL_PAIR,
    connector_supports_auth_mode,
    get_connector_auth_modes,
    get_connector_credential_env_pair,
    get_connector_credential_fields,
)
from kait_os_main.services.connector_handlers import connector_registry
from kait_os_main.services.system.authn import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connectors")


async def _emit_connector_sync_event(
    *,
    user_id: str,
    connector_id: str,
    action: str,
    data: dict[str, Any] | None = None,
) -> None:
    channel = get_global_channel()
    if not channel:
        return

    try:
        emitter = StateEmitter(user_id=user_id, global_channel=channel)
        await emitter.emit_connector_event(
            action=action,
            connector_id=connector_id,
            data=data,
        )
    except Exception as exc:
        logger.debug("[ConnectorConfigRouter] failed to emit connector sync event: %s", exc)


def _get_connector_auth_modes(config: dict[str, Any]) -> list[str]:
    """Compatibility wrapper over the auth capability SSOT."""
    return get_connector_auth_modes(config)


def _connector_supports_auth_mode(config: dict[str, Any], mode: str) -> bool:
    """Compatibility wrapper over the auth capability SSOT."""
    return connector_supports_auth_mode(config, mode)


def _resolve_credentials_auth_mode(config: dict[str, Any]) -> str | None:
    for mode in ("oauth2", "aksk_jwt", AUTH_MODE_STATIC_CREDENTIAL_PAIR, AUTH_MODE_COUPANG_HMAC):
        if _connector_supports_auth_mode(config, mode):
            return mode
    return None


def _resolve_credentials_env_keys(
    config: dict[str, Any],
    auth_mode: str,
) -> tuple[str | None, str | None]:
    if auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR:
        return get_connector_credential_env_pair(config, allow_legacy_fields=False)
    return get_connector_credential_env_pair(config)


_DIRECT_CREDENTIAL_AUTH_MODES = frozenset(
    {AUTH_MODE_STATIC_CREDENTIAL_PAIR, AUTH_MODE_COUPANG_HMAC}
)


def _is_direct_credentials_auth_mode(auth_mode: str | None) -> bool:
    return str(auth_mode or "").strip() in _DIRECT_CREDENTIAL_AUTH_MODES


def _resolve_direct_credential_fields(
    config: dict[str, Any],
    auth_mode: str,
) -> tuple[dict[str, Any], ...]:
    if not _is_direct_credentials_auth_mode(auth_mode):
        return ()
    return get_connector_credential_fields(config)


def _credential_source_status(
    fields: tuple[dict[str, Any], ...],
    values: dict[str, Any],
) -> tuple[bool, bool, list[str]]:
    required_env_keys = [
        str(field.get("env") or "").strip()
        for field in fields
        if bool(field.get("required", True))
    ]
    resolved_required = [key for key in required_env_keys if key and str(values.get(key) or "").strip()]
    complete = bool(required_env_keys) and len(resolved_required) == len(required_env_keys)
    partial = bool(resolved_required) and not complete
    missing = [key for key in required_env_keys if key not in resolved_required]
    return complete, partial, missing


def _is_valid_env_var_name(name: str) -> bool:
    normalized = str(name or "").strip()
    return bool(normalized) and normalized.replace("_", "").isalnum()


def _load_user_secret_values(user_id: str, encrypted_secrets: str | None) -> dict[str, str]:
    if not encrypted_secrets:
        return {}
    try:
        secrets = SecretEncryption.decrypt_secrets(user_id, encrypted_secrets)
    except Exception as exc:
        logger.error("Stored connector credentials could not be decrypted (user=%s)", str(user_id)[:8])
        raise HTTPException(
            status_code=500,
            detail="Stored connector credentials could not be decrypted; existing credentials were not modified.",
        ) from exc
    if not isinstance(secrets, dict):
        logger.error("Stored connector credentials have an invalid payload type (user=%s)", str(user_id)[:8])
        raise HTTPException(
            status_code=500,
            detail="Stored connector credentials have an invalid format; existing credentials were not modified.",
        )
    return secrets


def _normalize_runtime_env_overrides(raw: dict[str, Any] | None) -> dict[str, str]:
    normalized: dict[str, str] = {}
    if not isinstance(raw, dict):
        return normalized

    for key, value in raw.items():
        env_key = str(key or "").strip()
        if not _is_valid_env_var_name(env_key):
            raise HTTPException(status_code=400, detail=f"Invalid runtime env key: {key!r}")
        env_value = str(value or "").strip()
        if not env_value:
            continue
        normalized[env_key] = env_value
    return normalized


def _apply_connector_runtime_env_policy(config: dict[str, Any], overrides: dict[str, str]) -> dict[str, str]:
    expanded = dict(overrides)
    metadata = _get_connector_metadata(config)

    static_values = metadata.get("runtime_env_static_values", config.get("runtime_env_static_values"))
    if isinstance(static_values, dict):
        for key, value in static_values.items():
            env_key = str(key or "").strip()
            env_value = str(value or "").strip()
            if not env_key or not env_value:
                continue
            if not _is_valid_env_var_name(env_key):
                raise HTTPException(status_code=400, detail=f"Invalid runtime env key: {key!r}")
            expanded.setdefault(env_key, env_value)

    aliases = metadata.get("runtime_env_aliases", config.get("runtime_env_aliases"))
    if isinstance(aliases, dict):
        for alias_key, source_key in aliases.items():
            alias = str(alias_key or "").strip()
            source = str(source_key or "").strip()
            if not alias or not source:
                continue
            if not _is_valid_env_var_name(alias) or not _is_valid_env_var_name(source):
                raise HTTPException(status_code=400, detail=f"Invalid runtime env alias mapping: {alias_key!r}->{source_key!r}")
            source_value = expanded.get(source)
            if source_value:
                expanded.setdefault(alias, source_value)

    return expanded


def _get_connector_metadata(config: dict[str, Any]) -> dict[str, Any]:
    metadata = config.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _connector_token_validation_kind(config: dict[str, Any]) -> str:
    metadata = _get_connector_metadata(config)
    raw_value = metadata.get("token_validation", config.get("token_validation"))
    return str(raw_value or "").strip().lower()


def _validate_google_service_account_json_token(raw_token: str) -> str:
    try:
        payload = json.loads(raw_token)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="Google Vertex AI service account token must be valid JSON.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Google service account JSON must be an object.")

    if payload.get("type") != "service_account":
        raise HTTPException(status_code=400, detail="Google credential JSON must have type='service_account'.")

    required_fields = ("project_id", "private_key_id", "private_key", "client_email", "token_uri")
    missing = [field for field in required_fields if not str(payload.get(field) or "").strip()]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Google service account JSON is missing required field(s): {', '.join(missing)}",
        )

    client_email = str(payload.get("client_email") or "").strip()
    if not client_email.endswith(".iam.gserviceaccount.com"):
        raise HTTPException(
            status_code=400,
            detail="Google service account client_email must end with .iam.gserviceaccount.com.",
        )

    token_uri = str(payload.get("token_uri") or "").strip()
    allowed_token_uris = {
        "https://oauth2.googleapis.com/token",
        "https://accounts.google.com/o/oauth2/token",
    }
    if token_uri not in allowed_token_uris:
        raise HTTPException(
            status_code=400,
            detail="Google service account token_uri must be a Google OAuth token endpoint.",
        )

    universe_domain = str(payload.get("universe_domain") or "googleapis.com").strip()
    if universe_domain != "googleapis.com":
        raise HTTPException(
            status_code=400,
            detail="Google service account universe_domain must be googleapis.com.",
        )

    private_key = str(payload.get("private_key") or "")
    if "-----BEGIN PRIVATE KEY-----" not in private_key or "-----END PRIVATE KEY-----" not in private_key:
        raise HTTPException(
            status_code=400,
            detail="Google service account private_key must be a PEM private key.",
        )

    # Store a canonical compact JSON string. SecretEncryption encrypts the full value later.
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _normalize_connector_token_value(connector_id: str, config: dict[str, Any], raw_token: str) -> str:
    token = str(raw_token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="Token cannot be empty")

    validation_kind = _connector_token_validation_kind(config)
    if validation_kind == "google_service_account_json":
        return _validate_google_service_account_json_token(token)

    return token.strip('"').strip("'")


def _normalize_expires_in(expires_in: int | None, expires_at: str | None) -> int | None:
    if expires_in is not None:
        if int(expires_in) <= 0:
            raise HTTPException(status_code=400, detail="expires_in must be greater than 0")
        return int(expires_in)

    if not expires_at:
        return None

    raw_value = str(expires_at).strip()
    if not raw_value:
        return None

    try:
        normalized = raw_value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="expires_at must be a valid ISO-8601 datetime") from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    else:
        parsed = parsed.astimezone(UTC)

    expires_in_seconds = int((parsed - datetime.now(UTC)).total_seconds())
    if expires_in_seconds <= 0:
        raise HTTPException(status_code=400, detail="expires_at must point to a future time")
    return expires_in_seconds


def _collect_manual_token_required_runtime_env_keys(connector_id: str, config: dict[str, Any]) -> list[str]:
    required: list[str] = []

    def append_key(raw_key: Any) -> None:
        env_key = str(raw_key or "").strip()
        if env_key and env_key not in required:
            required.append(env_key)

    append_key(config.get("token_env"))

    metadata = _get_connector_metadata(config)
    for source in (config, metadata):
        raw_keys = source.get("required_runtime_env_keys") if isinstance(source, dict) else None
        if isinstance(raw_keys, list):
            for raw_key in raw_keys:
                append_key(raw_key)

    runtime_fields = metadata.get("runtime_env_fields")
    if isinstance(runtime_fields, list):
        for field in runtime_fields:
            if not isinstance(field, dict):
                continue
            if bool(field.get("required", False)):
                append_key(field.get("env"))

    connector_type = str(config.get("connector_type") or "").strip().lower()
    if connector_type == "mcp" and connector_id == "slack":
        append_key("SLACK_TEAM_ID")

    return required


def _build_manual_token_runtime_status(
    connector_id: str,
    config: dict[str, Any],
    *,
    has_server_token: bool,
    has_user_token: bool,
    user_secrets: dict[str, str],
) -> dict[str, Any]:
    required_runtime_env_keys = _collect_manual_token_required_runtime_env_keys(connector_id, config)
    resolved_runtime_env_keys: list[str] = []
    missing_runtime_env_keys: list[str] = []

    for key in required_runtime_env_keys:
        if os.getenv(key) or user_secrets.get(key):
            resolved_runtime_env_keys.append(key)
        else:
            missing_runtime_env_keys.append(key)

    connector_type = str(config.get("connector_type") or "").strip().lower()
    warnings: list[str] = []
    next_actions: list[str] = []
    manual_register_required = connector_type == "mcp"

    if manual_register_required:
        next_actions.append("register_tools")

    if connector_id == "slack":
        warnings.append("Slack MCP manual-token mode requires SLACK_TEAM_ID in addition to SLACK_BOT_TOKEN.")
    elif connector_id == "google_drive":
        warnings.append("Google Drive MCP manual-token mode works best when refresh_token and expiry metadata are also provided.")
    elif connector_type == "mcp":
        warnings.append("MCP manual-token mode does not auto-register tools; explicit register step is still required.")

    runtime_ready = len(missing_runtime_env_keys) == 0 and (has_server_token or has_user_token)
    if missing_runtime_env_keys:
        next_actions.append("provide_missing_runtime_env_keys")

    return {
        "runtime_ready": runtime_ready,
        "required_runtime_env_keys": required_runtime_env_keys,
        "resolved_runtime_env_keys": resolved_runtime_env_keys,
        "missing_runtime_env_keys": missing_runtime_env_keys,
        "manual_register_required": manual_register_required,
        "warnings": warnings,
        "next_actions": next_actions,
    }


class ConnectorCredentialsRequest(BaseModel):
    """Credential-backed connector request.

    OAuth2/AK-SK compatibility callers use the legacy named fields. Generic
    static credential pairs use the keyed ``credentials`` envelope exclusively.
    """

    client_id: str | None = None
    client_secret: str | None = None
    redirect_uri: str | None = None
    credentials: dict[str, str] | None = None


class ConnectorToolRegistrationReceipt(BaseModel):
    """커넥터 auth 저장 후 tool registration 완료 증거."""

    attempted: bool = False
    status: str = "skipped"
    reason: str | None = None
    discovered_count: int = 0
    pending_count: int = 0
    registered_count: int = 0
    tool_names: list[str] = []
    error: str | None = None


class ConnectorCredentialsResponse(BaseModel):
    """자격 증명 저장 응답"""

    connector_id: str
    status: str  # "configured", "updated"
    is_ready: bool
    auth_mode: str | None = None
    is_connected: bool = False
    tool_registration: ConnectorToolRegistrationReceipt = Field(default_factory=ConnectorToolRegistrationReceipt)


async def _upsert_credentials_backed_connector(
    *,
    db: AsyncSession,
    user_id,
    connector_id: str,
    config: dict[str, Any],
    auth_mode: str,
) -> None:
    from kait_os_main.crud.user import crud_user_connector

    connector_type = str(config.get("connector_type") or "rest").strip() or "rest"
    display_name = str(config.get("display_name") or connector_id).strip() or connector_id
    description = config.get("description")
    icon_url = config.get("icon_url")

    existing = await crud_user_connector.get_connector(db, user_id, connector_id)
    merged_config = dict(existing.config or {}) if existing and isinstance(existing.config, dict) else {}
    merged_config["auth_type"] = auth_mode

    if existing:
        await crud_user_connector.update_connector(
            db,
            user_id,
            connector_id,
            status="connected",
            status_message=None,
            config=merged_config,
            display_name=display_name,
            description=description,
            icon_url=icon_url,
        )
    else:
        await crud_user_connector.create_connector(
            db,
            user_id,
            connector_id,
            connector_type=connector_type,
            display_name=display_name,
            description=description,
            icon_url=icon_url,
            config=merged_config,
        )


async def _try_auto_register_rest_connector_tools(
    *,
    db: AsyncSession,
    user_id,
    connector_id: str,
    config: dict[str, Any],
) -> ConnectorToolRegistrationReceipt:
    connector_type = str(config.get("connector_type") or "").strip().lower()
    if connector_type != "rest":
        return ConnectorToolRegistrationReceipt(status="skipped", reason="non_rest_connector")

    handler = connector_registry.get_handler(connector_id)
    if not handler:
        logger.info(
            "[ConnectorToken] auto-registration skipped: no REST handler (connector_id=%s user=%s)",
            connector_id,
            str(user_id)[:8],
            extra={"connector_id": connector_id, "user_id_short": str(user_id)[:8], "stage": "auto_register_no_handler"},
        )
        return ConnectorToolRegistrationReceipt(attempted=True, status="skipped", reason="no_handler")

    try:
        logger.info(
            "[ConnectorToken] discovering REST connector tools (connector_id=%s user=%s)",
            connector_id,
            str(user_id)[:8],
            extra={"connector_id": connector_id, "user_id_short": str(user_id)[:8], "stage": "auto_register_discover"},
        )
        tools = await handler.discover_tools(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            config=config,
        )
        discovered_tools = [tool for tool in tools if isinstance(tool, dict)]
        pending_tools = [tool for tool in discovered_tools if not bool(tool.get("registered"))]
        pending_names = [str(tool.get("name") or tool.get("toolName") or "").strip() for tool in pending_tools]
        pending_names = [name for name in pending_names if name]

        if not pending_tools:
            logger.info(
                "[ConnectorToken] REST connector tools already registered (connector_id=%s user=%s discovered=%d)",
                connector_id,
                str(user_id)[:8],
                len(discovered_tools),
                extra={
                    "connector_id": connector_id,
                    "user_id_short": str(user_id)[:8],
                    "stage": "auto_register_up_to_date",
                    "discovered_count": len(discovered_tools),
                },
            )
            return ConnectorToolRegistrationReceipt(
                attempted=True,
                status="up_to_date",
                discovered_count=len(discovered_tools),
                pending_count=0,
                registered_count=0,
                tool_names=[],
            )

        logger.info(
            "[ConnectorToken] registering REST connector tools (connector_id=%s user=%s pending=%d tools=%s)",
            connector_id,
            str(user_id)[:8],
            len(pending_tools),
            pending_names,
            extra={
                "connector_id": connector_id,
                "user_id_short": str(user_id)[:8],
                "stage": "auto_register_register",
                "pending_count": len(pending_tools),
                "tool_names": pending_names,
            },
        )
        await handler.register_tools(
            db=db,
            user_id=user_id,
            connector_id=connector_id,
            config=config,
        )
        await db.commit()
        logger.info(
            "[ConnectorToken] registered REST connector tools (connector_id=%s user=%s registered=%d)",
            connector_id,
            str(user_id)[:8],
            len(pending_tools),
            extra={
                "connector_id": connector_id,
                "user_id_short": str(user_id)[:8],
                "stage": "auto_register_done",
                "registered_count": len(pending_tools),
                "tool_names": pending_names,
            },
        )
        return ConnectorToolRegistrationReceipt(
            attempted=True,
            status="registered",
            discovered_count=len(discovered_tools),
            pending_count=len(pending_tools),
            registered_count=len(pending_tools),
            tool_names=pending_names,
        )
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            try:
                await rollback()
            except Exception:
                logger.debug("[ConnectorConfigRouter] rollback failed after auto-registration error")
        logger.exception(
            "[ConnectorToken] failed to auto-register REST connector tools (connector_id=%s user=%s)",
            connector_id,
            str(user_id)[:8],
            extra={"connector_id": connector_id, "user_id_short": str(user_id)[:8], "stage": "auto_register_error"},
        )
        return ConnectorToolRegistrationReceipt(
            attempted=True,
            status="error",
            reason="registration_failed",
            error=str(exc),
        )


@router.post("/{connector_id}/credentials", response_model=ConnectorCredentialsResponse)
async def set_connector_credentials(
    connector_id: str,
    payload: ConnectorCredentialsRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorCredentialsResponse:
    """
    사용자별 credential-backed 커넥터 설정을 저장한다.

    Ownership boundary:
    - OAuth2 client ID/secret은 authorization bootstrap용 application credential이며
      ``UserExecutorConfig.encrypted_secrets``가 canonical owner다.
    - OAuth callback에서 발급된 access/refresh token은 별도 경로를 통해
      ``UserConnector.encrypted_credentials``에 canonical 저장된다.
    - Typed direct provider credentials는 이 함수의 direct-credential branch에서
      registry persistence로 위임되며 ``UserConnector.encrypted_credentials``가 canonical owner다.

    OAuth client key naming은 manifest의 ``client_id_env`` / ``client_secret_env``를 따른다.

    예:
    - GOOGLE_CLIENT_ID: encrypted(user's client_id)
    - GOOGLE_CLIENT_SECRET: encrypted(user's client_secret)
    """
    # 커넥터 설정 조회
    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    credentials_auth_mode = _resolve_credentials_auth_mode(config)
    if not credentials_auth_mode:
        raise HTTPException(status_code=400, detail="This connector does not use credential-based authentication")

    client_id_env, client_secret_env = _resolve_credentials_env_keys(config, credentials_auth_mode)
    redirect_uri_env = config.get("redirect_uri_env")

    if _is_direct_credentials_auth_mode(credentials_auth_mode):
        if payload.client_id is not None or payload.client_secret is not None:
            raise HTTPException(
                status_code=400,
                detail="Typed direct credentials require the keyed credentials envelope",
            )
        credential_fields = get_connector_credential_fields(config)
        expected_keys = [str(field.get("key") or "").strip() for field in credential_fields]
        provided_credentials = payload.credentials if isinstance(payload.credentials, dict) else {}
        normalized_credentials = {
            str(key): str(value or "").strip()
            for key, value in provided_credentials.items()
        }
        if not expected_keys or set(normalized_credentials) != set(expected_keys):
            raise HTTPException(
                status_code=400,
                detail=f"Typed direct credentials require exactly: {', '.join(expected_keys)}",
            )

        from kait_os_main.crud.user import crud_user_connector

        existing = await crud_user_connector.get_connector(db, current_user.user_id, connector_id)
        try:
            persist_credentials = (
                connector_registry.persist_static_credential_pair
                if credentials_auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR
                else connector_registry.persist_direct_credentials
            )
            is_update = await persist_credentials(
                db=db,
                user_id=current_user.user_id,
                connector_id=connector_id,
                display_name=str(config.get("display_name") or connector_id),
                credentials=normalized_credentials,
                config_updates={"credential_source": "user"},
            )
        except (RuntimeError, ValueError) as exc:
            await db.rollback()
            status_code = 400 if isinstance(exc, ValueError) else 500
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

        tool_registration = await _try_auto_register_rest_connector_tools(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            config=config,
        )
        action = "updated" if is_update or existing is not None else "connected"
        await _emit_connector_sync_event(
            user_id=str(current_user.user_id),
            connector_id=connector_id,
            action=action,
            data={
                "source": "set_connector_credentials",
                "auth_mode": credentials_auth_mode,
                "tool_registration": tool_registration.model_dump(),
            },
        )
        return ConnectorCredentialsResponse(
            connector_id=connector_id,
            status="updated" if is_update else "configured",
            is_ready=True,
            auth_mode=credentials_auth_mode,
            is_connected=True,
            tool_registration=tool_registration,
        )

    if not client_id_env or not client_secret_env:
        raise HTTPException(status_code=400, detail="Connector configuration is missing credential env keys")

    normalized_client_id = str(payload.client_id or "").strip()
    normalized_client_secret = str(payload.client_secret or "").strip()
    if not normalized_client_id or not normalized_client_secret:
        raise HTTPException(status_code=400, detail="Both client_id and client_secret are required")

    if credentials_auth_mode == "oauth2" and isinstance(redirect_uri_env, str) and redirect_uri_env:
        redirect_uri = (payload.redirect_uri or "").strip()
        if not redirect_uri:
            raise HTTPException(
                status_code=400,
                detail=f"redirect_uri is required for this connector ({redirect_uri_env})",
            )

        parsed = urlparse(redirect_uri)
        scheme = (parsed.scheme or "").lower()
        hostname = (parsed.hostname or "").lower()
        is_local_http = scheme == "http" and hostname in {"localhost", "127.0.0.1", "::1"}
        redirect_uri_https_only = bool(config.get("redirect_uri_https_only", False))
        if redirect_uri_https_only and scheme != "https":
            raise HTTPException(
                status_code=400,
                detail=f"{connector_id} redirect_uri must use https. Configure HTTPS redirect URL in provider OAuth settings.",
            )
        if scheme != "https" and not is_local_http:
            raise HTTPException(
                status_code=400,
                detail="redirect_uri must use https (or http://localhost for local development).",
            )

    # 기존 설정 조회 또는 생성
    executor_config = await crud_user_executor_config.get_or_create_user_config(db, current_user.user_id)

    # 기존 secrets 복호화 (SecretEncryption 사용)
    user_id_str = str(current_user.user_id)
    secrets = _load_user_secret_values(user_id_str, executor_config.encrypted_secrets)

    # 자격 증명 저장 (평문 - SecretEncryption이 전체 dict를 암호화)
    is_update = client_id_env in secrets
    secrets[client_id_env] = normalized_client_id
    secrets[client_secret_env] = normalized_client_secret
    if isinstance(redirect_uri_env, str) and redirect_uri_env and isinstance(payload.redirect_uri, str):
        redirect_uri_value = payload.redirect_uri.strip()
        if redirect_uri_value:
            secrets[redirect_uri_env] = redirect_uri_value

    # 재암호화하여 DB 업데이트
    executor_config.encrypted_secrets = SecretEncryption.encrypt_secrets(user_id_str, secrets)
    if credentials_auth_mode != "oauth2":
        await _upsert_credentials_backed_connector(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            config=config,
            auth_mode=credentials_auth_mode,
        )
    await db.commit()
    connector_registry.increment_epoch()
    await _emit_connector_sync_event(
        user_id=user_id_str,
        connector_id=connector_id,
        action="updated",
        data={"source": "set_connector_credentials"},
    )

    logger.info(
        "Saved connector credentials for '%s' (user=%s, status=%s)",
        connector_id,
        str(current_user.user_id)[:8],
        "updated" if is_update else "configured",
    )

    return ConnectorCredentialsResponse(
        connector_id=connector_id,
        status="updated" if is_update else "configured",
        is_ready=True,
        auth_mode=credentials_auth_mode,
        is_connected=credentials_auth_mode != "oauth2",
    )


@router.get("/{connector_id}/credentials/status")
async def get_connector_credentials_status(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    사용자의 커넥터 자격 증명 설정 상태 조회

    Returns:
        has_server_credentials: 서버 환경변수에 자격 증명이 있는지
        has_user_credentials: 사용자가 자격 증명을 설정했는지
        is_ready: OAuth 시작 가능 여부
    """
    import os

    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    credentials_auth_mode = _resolve_credentials_auth_mode(config)
    if not credentials_auth_mode:
        raise HTTPException(status_code=400, detail="This connector does not use credential-based authentication")

    client_id_env, client_secret_env = _resolve_credentials_env_keys(config, credentials_auth_mode)
    redirect_uri_env = config.get("redirect_uri_env")
    credential_fields = _resolve_direct_credential_fields(config, credentials_auth_mode)

    server_values: dict[str, Any] = {}
    if credential_fields:
        server_values = {
            str(field.get("env") or "").strip(): os.getenv(str(field.get("env") or ""))
            for field in credential_fields
        }
        has_server_credentials, has_server_partial_credentials, missing_server_credential_env_keys = (
            _credential_source_status(credential_fields, server_values)
        )
    else:
        has_server_credentials = bool(
            client_id_env and os.getenv(client_id_env) and client_secret_env and os.getenv(client_secret_env)
        )
        has_server_partial_credentials = bool(
            bool(client_id_env and os.getenv(client_id_env))
            != bool(client_secret_env and os.getenv(client_secret_env))
        )
        missing_server_credential_env_keys = []
    has_server_redirect_uri = bool(redirect_uri_env and os.getenv(redirect_uri_env))

    # 사용자 자격 증명 체크
    secrets: dict[str, str] = {}
    has_user_credentials = False
    has_user_partial_credentials = False
    missing_user_credential_env_keys: list[str] = []
    has_user_redirect_uri = False
    executor_config = await crud_user_executor_config.get_user_config(db, current_user.user_id)
    if executor_config and executor_config.encrypted_secrets:
        secrets = _load_user_secret_values(str(current_user.user_id), executor_config.encrypted_secrets)
        if credential_fields:
            has_user_credentials, has_user_partial_credentials, missing_user_credential_env_keys = (
                _credential_source_status(credential_fields, secrets)
            )
        else:
            has_user_credentials = bool(secrets.get(client_id_env) and secrets.get(client_secret_env))
            has_user_partial_credentials = bool(
                bool(client_id_env and secrets.get(client_id_env))
                != bool(client_secret_env and secrets.get(client_secret_env))
            )
        has_user_redirect_uri = bool(redirect_uri_env and secrets.get(redirect_uri_env))

    connector_instance = None
    if _is_direct_credentials_auth_mode(credentials_auth_mode):
        from kait_os_main.crud.user import crud_user_connector

        connector_instance = await crud_user_connector.get_connector(db, current_user.user_id, connector_id)

    is_ready = has_server_credentials or has_user_credentials
    is_connected = bool(connector_instance and connector_instance.status == "connected")
    next_actions: list[str] = []
    warnings: list[str] = []
    if _is_direct_credentials_auth_mode(credentials_auth_mode):
        warnings.append("Credential sets are never mixed across user and server sources.")
        if has_server_credentials and not is_connected:
            next_actions.append("connect_server_credentials")
        elif not is_ready:
            next_actions.append("provide_complete_credentials")

    return {
        "connector_id": connector_id,
        "auth_mode": credentials_auth_mode,
        "available_auth_modes": _get_connector_auth_modes(config),
        "client_id_env": client_id_env,
        "client_secret_env": client_secret_env,
        "redirect_uri_env": redirect_uri_env,
        "metadata": _get_connector_metadata(config),
        "credential_fields": list(credential_fields),
        "has_server_credentials": has_server_credentials,
        "has_user_credentials": has_user_credentials,
        "has_server_partial_credentials": has_server_partial_credentials,
        "has_user_partial_credentials": has_user_partial_credentials,
        "missing_server_credential_env_keys": missing_server_credential_env_keys,
        "missing_user_credential_env_keys": missing_user_credential_env_keys,
        "has_server_redirect_uri": has_server_redirect_uri,
        "has_user_redirect_uri": has_user_redirect_uri,
        "is_ready": is_ready,
        "runtime_ready": is_ready,
        "is_connected": is_connected,
        "provider_validation": "not_checked",
        "warnings": warnings,
        "next_actions": next_actions,
    }


@router.delete("/{connector_id}/credentials")
async def delete_connector_credentials(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    사용자의 커넥터 자격 증명 삭제

    Note: 서버 환경변수는 삭제되지 않음 (사용자별 설정만 삭제)
    """
    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    credentials_auth_mode = _resolve_credentials_auth_mode(config)
    if not credentials_auth_mode:
        raise HTTPException(status_code=400, detail="This connector does not use credential-based authentication")

    client_id_env, client_secret_env = _resolve_credentials_env_keys(config, credentials_auth_mode)

    if _is_direct_credentials_auth_mode(credentials_auth_mode):
        try:
            remove_credentials = (
                connector_registry.remove_static_credential_pair
                if credentials_auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR
                else connector_registry.remove_direct_credentials
            )
            removed = await remove_credentials(
                db=db,
                user_id=current_user.user_id,
                connector_id=connector_id,
            )
        except ValueError as exc:
            await db.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            await db.rollback()
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        if not removed:
            return {"status": "not_found", "message": "No user credentials for this connector"}

        await _emit_connector_sync_event(
            user_id=str(current_user.user_id),
            connector_id=connector_id,
            action="updated",
            data={
                "source": "delete_connector_credentials",
                "direct_credentials_removed": True,
                "credential_pair_removed": credentials_auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR,
            },
        )
        return {"status": "deleted", "connector_id": connector_id}

    executor_config = await crud_user_executor_config.get_user_config(db, current_user.user_id)
    if not executor_config or not executor_config.encrypted_secrets:
        return {"status": "not_found", "message": "No user credentials to delete"}

    user_id_str = str(current_user.user_id)
    try:
        from kait_os_main.crud.user import crud_user_connector

        secrets = _load_user_secret_values(user_id_str, executor_config.encrypted_secrets)
        deleted = False

        if client_id_env and client_id_env in secrets:
            del secrets[client_id_env]
            deleted = True
        if client_secret_env and client_secret_env in secrets:
            del secrets[client_secret_env]
            deleted = True

        if deleted:
            if credentials_auth_mode != "oauth2":
                await crud_user_connector.delete_connector(db, current_user.user_id, connector_id)
            # 남은 secrets가 있으면 재암호화, 없으면 None
            if secrets:
                executor_config.encrypted_secrets = SecretEncryption.encrypt_secrets(user_id_str, secrets)
            else:
                executor_config.encrypted_secrets = None
            await db.commit()
            connector_registry.increment_epoch()
            await _emit_connector_sync_event(
                user_id=user_id_str,
                connector_id=connector_id,
                action="updated",
                data={"source": "delete_connector_credentials"},
            )
            return {"status": "deleted", "connector_id": connector_id}
        else:
            return {"status": "not_found", "message": "No user credentials for this connector"}

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Failed to delete connector credentials for connector '%s'", connector_id)
        raise HTTPException(status_code=500, detail="Failed to delete connector credentials") from exc


@router.post("/{connector_id}/credentials/connect", response_model=ConnectorCredentialsResponse)
async def connect_connector_credentials(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorCredentialsResponse:
    """Activate a complete server-owned typed direct-credential set for this user."""
    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")
    credentials_auth_mode = _resolve_credentials_auth_mode(config)
    if not _is_direct_credentials_auth_mode(credentials_auth_mode):
        raise HTTPException(status_code=400, detail="This connector does not use typed direct credentials")

    from kait_os_main.crud.user import crud_user_connector

    existing = await crud_user_connector.get_connector(db, current_user.user_id, connector_id)
    try:
        activate_credentials = (
            connector_registry.activate_static_credential_pair_from_server
            if credentials_auth_mode == AUTH_MODE_STATIC_CREDENTIAL_PAIR
            else connector_registry.activate_direct_credentials_from_server
        )
        is_update = await activate_credentials(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            display_name=str(config.get("display_name") or connector_id),
        )
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        await db.rollback()
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    tool_registration = await _try_auto_register_rest_connector_tools(
        db=db,
        user_id=current_user.user_id,
        connector_id=connector_id,
        config=config,
    )
    action = "updated" if is_update or existing is not None else "connected"
    await _emit_connector_sync_event(
        user_id=str(current_user.user_id),
        connector_id=connector_id,
        action=action,
        data={
            "source": "connect_connector_credentials",
            "auth_mode": credentials_auth_mode,
            "tool_registration": tool_registration.model_dump(),
        },
    )
    return ConnectorCredentialsResponse(
        connector_id=connector_id,
        status="updated" if is_update else "configured",
        is_ready=True,
        auth_mode=credentials_auth_mode,
        is_connected=True,
        tool_registration=tool_registration,
    )


# ==================== Token 타입 커넥터 (Notion, Slack 등) ====================


class ConnectorTokenRequest(BaseModel):
    """토큰 타입 커넥터 요청"""

    token: str
    refresh_token: str | None = None
    expires_in: int | None = None
    expires_at: str | None = None
    runtime_env_overrides: dict[str, str] | None = None


class ConnectorTokenResponse(BaseModel):
    """토큰 저장 응답"""

    connector_id: str
    status: str  # "connected", "updated"
    is_connected: bool
    tool_registration: ConnectorToolRegistrationReceipt = Field(default_factory=ConnectorToolRegistrationReceipt)


@router.post("/{connector_id}/token", response_model=ConnectorTokenResponse)
async def set_connector_token(
    connector_id: str,
    payload: ConnectorTokenRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectorTokenResponse:
    """
    Token 타입 커넥터 연결 (Notion, Slack 등)

    auth_type: "token"인 커넥터에 사용
    토큰을 암호화하여 저장하고 UserConnector로 연결 상태 추적

    저장 위치:
    - UserConnector.encrypted_credentials: connector-scoped canonical token owner
    - UserExecutorConfig.encrypted_secrets: runtime env projection for ${ENV_KEY} resolution
    """
    from kait_os_main.crud.user import crud_user_connector

    # 커넥터 설정 조회
    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    if not _connector_supports_auth_mode(config, "token"):
        auth_type = config.get("auth_type")
        raise HTTPException(
            status_code=400, detail=f"This connector uses '{auth_type}' authentication, not token-based"
        )

    token_env = config.get("token_env")
    if not token_env:
        raise HTTPException(status_code=400, detail="Connector configuration is missing token_env key")

    normalized_token = _normalize_connector_token_value(connector_id, config, payload.token)

    normalized_refresh_token = payload.refresh_token.strip().strip('"').strip("'") if payload.refresh_token else None
    normalized_expires_in = _normalize_expires_in(payload.expires_in, payload.expires_at)
    normalized_runtime_env_overrides = _apply_connector_runtime_env_policy(
        config,
        _normalize_runtime_env_overrides(payload.runtime_env_overrides),
    )


    user_id_str = str(current_user.user_id)
    is_update = await crud_user_connector.get_connector(db, current_user.user_id, connector_id) is not None

    logger.info(
        "[ConnectorToken] saving token connector (connector_id=%s user=%s status=%s)",
        connector_id,
        user_id_str[:8],
        "updated" if is_update else "connected",
        extra={
            "connector_id": connector_id,
            "user_id_short": user_id_str[:8],
            "stage": "token_save_start",
            "is_update": is_update,
        },
    )

    # UserConnector에 연결 상태 기록
    try:
        await connector_registry.persist_token(
            db=db,
            user_id=current_user.user_id,
            connector_id=connector_id,
            display_name=config.get("display_name", connector_id),
            access_token=normalized_token,
            refresh_token=normalized_refresh_token,
            expires_in=normalized_expires_in,
            runtime_env_overrides=normalized_runtime_env_overrides or None,
            config_updates={"auth_type": "token", "selected_auth_mode": "token"},
        )
    except Exception as exc:
        logger.error("Failed to persist token connector '%s' for user=%s: %s", connector_id, str(current_user.user_id)[:8], exc)
        await db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Failed to save token for connector",
        )

    tool_registration = await _try_auto_register_rest_connector_tools(
        db=db,
        user_id=current_user.user_id,
        connector_id=connector_id,
        config=config,
    )

    await _emit_connector_sync_event(
        user_id=str(current_user.user_id),
        connector_id=connector_id,
        action="updated" if is_update else "connected",
        data={
            "source": "set_connector_token",
            "tool_registration": tool_registration.model_dump(),
        },
    )

    logger.info(
        "[ConnectorToken] completed token connector connection (connector_id=%s user=%s status=%s tool_registration_status=%s registered=%d)",
        connector_id,
        str(current_user.user_id)[:8],
        "updated" if is_update else "connected",
        tool_registration.status,
        tool_registration.registered_count,
        extra={
            "connector_id": connector_id,
            "user_id_short": str(current_user.user_id)[:8],
            "stage": "token_save_done",
            "status": "updated" if is_update else "connected",
            "tool_registration": tool_registration.model_dump(),
        },
    )

    return ConnectorTokenResponse(
        connector_id=connector_id,
        status="updated" if is_update else "connected",
        is_connected=True,
        tool_registration=tool_registration,
    )


@router.get("/{connector_id}/token/status")
async def get_connector_token_status(
    connector_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    Token 타입 커넥터의 토큰 설정 상태 조회
    """

    config = connector_registry.get_config_safe(connector_id)
    if not config:
        raise HTTPException(status_code=404, detail=f"Connector '{connector_id}' not found")

    if not _connector_supports_auth_mode(config, "token"):
        raise HTTPException(status_code=400, detail="This is not a token-type connector")

    token_env = config.get("token_env")

    # 서버 환경변수 체크
    has_server_token = bool(token_env and os.getenv(token_env))

    # 사용자 토큰 체크
    executor_config = await crud_user_executor_config.get_user_config(db, current_user.user_id)
    secrets = _load_user_secret_values(
        str(current_user.user_id),
        executor_config.encrypted_secrets if executor_config else None,
    )
    has_user_token = bool(token_env and secrets.get(token_env))

    runtime_status = _build_manual_token_runtime_status(
        connector_id,
        config,
        has_server_token=has_server_token,
        has_user_token=has_user_token,
        user_secrets=secrets,
    )

    return {
        "connector_id": connector_id,
        "connector_type": config.get("connector_type"),
        "auth_type": "token",
        "available_auth_modes": _get_connector_auth_modes(config),
        "token_env": token_env,
        "has_server_token": has_server_token,
        "has_user_token": has_user_token,
        "is_ready": has_server_token or has_user_token,
        **runtime_status,
    }
