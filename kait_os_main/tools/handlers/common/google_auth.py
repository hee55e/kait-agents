"""Google provider API-key resolution shared by Google tool handlers."""

from __future__ import annotations

import logging
import os
from typing import Any, Protocol

from kait_os_main.tools.handlers.common.handler_io import context_value


class GoogleEnvResolver(Protocol):
    async def get(self, *, key: str, user_id: object | None = None, db: object | None = None) -> object | None: ...


async def resolve_google_api_key(
    context: dict[str, Any] | None,
    *,
    env_resolver: GoogleEnvResolver,
    logger: logging.Logger,
    log_prefix: str,
    connector_id: str = "google",
    token_env: str = "GOOGLE_API_KEY",
    alias_env: str = "GEMINI_API_KEY",
) -> str | None:
    db = context_value(context, "db")
    user = context_value(context, "user", "user_id")
    user_id = getattr(user, "user_id", user) if user is not None else None

    # Prefer connected-provider runtime tokens when available, but do not let a
    # missing connector token shadow the standard User Env/System Env SSOT.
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
            logger.warning("[%s] User-scoped Google connector token lookup failed; falling back to env resolver: %s", log_prefix, exc)

    for key in (token_env, alias_env):
        try:
            token = await env_resolver.get(key=key, user_id=user_id, db=db)
            if token:
                return str(token)
        except Exception as exc:
            logger.warning("[%s] Env resolver lookup failed for %s: %s", log_prefix, key, exc)

    for key in (token_env, alias_env):
        token = os.environ.get(key)
        if token:
            return token.strip()
    return None


__all__ = ["GoogleEnvResolver", "resolve_google_api_key"]
