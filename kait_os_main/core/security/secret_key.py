from __future__ import annotations

import os
import secrets


_AUTO_GENERATED_SECRET_KEY: str | None = None


def resolve_secret_key() -> str:
    """Resolve SECRET_KEY with fail-closed behavior in production."""
    global _AUTO_GENERATED_SECRET_KEY

    secret_key = (os.getenv("SECRET_KEY") or "").strip()
    if secret_key:
        return secret_key

    environment = (os.getenv("ENVIRONMENT") or "development").strip().lower()
    if environment in {"production", "prod"}:
        raise RuntimeError("SECRET_KEY must be set in production environment")

    generated = secrets.token_urlsafe(48)
    _AUTO_GENERATED_SECRET_KEY = generated
    os.environ["SECRET_KEY"] = generated
    return generated


def resolve_explicit_shared_secret_key() -> str | None:
    """Return only an explicitly configured secret safe for cross-boundary provenance.

    Development bootstrapping may generate a process-local ``SECRET_KEY``. That
    key is suitable for local runtime continuity but cannot prove provenance to
    another process, so signed cross-boundary contracts must reject it.
    """
    secret_key = (os.getenv("SECRET_KEY") or "").strip()
    if not secret_key or secret_key == _AUTO_GENERATED_SECRET_KEY:
        return None
    return secret_key
