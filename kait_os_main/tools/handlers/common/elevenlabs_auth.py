"""ElevenLabs provider API-key resolution shared by ElevenLabs tool handlers."""

from __future__ import annotations

import logging
import os
from typing import Any, Protocol

from kait_os_main.tools.handlers.common.handler_io import context_value


class ElevenLabsEnvResolver(Protocol):
    async def get(self, *, key: str, user_id: object | None = None, db: object | None = None) -> object | None: ...


async def resolve_elevenlabs_api_key(
    context: dict[str, Any] | None,
    *,
    env_resolver: ElevenLabsEnvResolver,
    logger: logging.Logger,
    log_prefix: str,
    connector_id: str = "elevenlabs",
    token_env: str = "ELEVENLABS_API_KEY",
) -> str | None:
    """Resolve the connector token first, then UserEnv and process env fallbacks."""

    db = context_value(context, "db")
    user = context_value(context, "user", "user_id")
    user_id = getattr(user, "user_id", user) if user is not None else None

    if db is not None and user_id is not None:
        try:
            from kait_os_main.services.connector_handlers import connector_registry

            token = await connector_registry.get_runtime_access_token(
                db=db,
                user_id=user_id,
                connector_id=connector_id,
                requested_env_key=token_env,
            )
            if token:
                return str(token)
        except Exception as exc:
            logger.warning(
                "[%s] User-scoped ElevenLabs connector token lookup failed; falling back to env resolver: %s",
                log_prefix,
                exc,
            )

    try:
        token = await env_resolver.get(key=token_env, user_id=user_id, db=db)
        if token:
            return str(token)
    except Exception as exc:
        logger.warning("[%s] Env resolver lookup failed for %s: %s", log_prefix, token_env, exc)

    token = os.environ.get(token_env)
    return token.strip() if token else None


async def record_elevenlabs_auth_failure(context: dict[str, Any] | None, *, rejected_key: str) -> bool:
    """Record a provider 401 only if it rejected the currently selected connector.

    Never overwrite credentials or switch to an unrelated legacy key. The caller
    owns transaction commit; a missing DB or changed credential is a no-op.
    """
    import hmac
    db = context_value(context, 'db')
    user = context_value(context, 'user', 'user_id')
    user_id = getattr(user, 'user_id', user) if user is not None else None
    if db is None or user_id is None:
        return False
    from kait_os_main.services.connector_handlers import connector_registry
    from kait_os_main.crud.user import crud_user_connector
    selected = await connector_registry.get_runtime_access_token(
        db=db, user_id=user_id, connector_id='elevenlabs', requested_env_key='ELEVENLABS_API_KEY',
    )
    if not isinstance(selected, str) or not hmac.compare_digest(selected, rejected_key):
        return False
    await crud_user_connector.mark_connector_error(
        db, user_id, 'elevenlabs',
        error_message='Provider rejected current ElevenLabs credential (HTTP 401); update the connector key.',
    )
    await db.flush()
    return True


__all__ = ["ElevenLabsEnvResolver", "resolve_elevenlabs_api_key"]
