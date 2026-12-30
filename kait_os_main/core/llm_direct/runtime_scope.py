"""Runtime scope helpers for direct-provider side-effect persistence.

DirectLLM wraps processor config under provider.config["config"] while some
callers also project scope fields at the top level. Provider-native generated
media persistence must read both shapes so gallery/storage metadata keeps the
runtime user/AI/session owner.
"""

from __future__ import annotations

from typing import Any


def resolve_runtime_scope_value(config: Any, *keys: str) -> Any | None:
    """Return the first non-empty runtime scope value from top-level or nested config.

    Supported shapes:
    - {"runtime_user_id": "..."}
    - {"config": {"runtime_user_id": "..."}}

    The nested shape is the normal DirectLLM provider configuration envelope.
    """
    if not isinstance(config, dict):
        return None

    search_spaces: list[dict[str, Any]] = [config]
    nested = config.get("config")
    if isinstance(nested, dict):
        search_spaces.append(nested)

    for space in search_spaces:
        for key in keys:
            value = space.get(key)
            if value is not None and str(value).strip():
                return value
    return None
