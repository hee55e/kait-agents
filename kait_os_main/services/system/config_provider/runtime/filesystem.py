"""
FileSystem Config Provider

Purpose:
- Parse FILESYSTEM_CONFIG (JSON) into FileSystemConfig
- Support hot-reloading by resolving config at runtime (no restart required)

Resolution order:
1) request context overrides (filesystem_config / filesystem_config_json)
2) user env (DB) key: FILESYSTEM_CONFIG
3) process env var: FILESYSTEM_CONFIG
4) deprecated fallbacks: FILESYSTEM_ALLOWED_DIRECTORIES (DB/env) -> allowed_paths
"""

from __future__ import annotations

import hashlib
import os
from types import MappingProxyType
from typing import Any
from pathlib import Path
from uuid import UUID

from kait_os_main.core.interfaces.filesystem import (
    FileSystemConfig,
    FileSystemPolicySnapshot,
    MAX_FILESYSTEM_MAX_OUTPUT_CHARS,
    MIN_FILESYSTEM_MAX_OUTPUT_CHARS,
)
from kait_os_main.core.interfaces.tool_policy import get_policy_snapshot_payload
from kait_os_main.core.common.env_flags import coerce_bool_value
from kait_os_main.core.common.env_flags import is_truthy_env_var
from kait_os_main.utils.db_session_state import is_db_session_usable

from .common import merge_tool_execution_context as _merge_tool_execution_context
from ..core import (
    coerce_user_identifier,
    get_cached_user_env_value,
    normalize_action_policies,
    normalize_paths,
    parse_json_value,
)


_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY = "_filesystem_config_cache"


def _is_local_unrestricted_filesystem_enabled() -> bool:
    """
    Keep filesystem behavior configurable through FILESYSTEM_CONFIG while still
    allowing the local unrestricted runtime flag to apply as a safe default.

    NOTE:
    - Runtime flag name is historical (`KAIT_LOCAL_UNRESTRICTED_SANDBOX`).
    - In client-local trusted mode, users can opt-in unrestricted mode via FILESYSTEM_CONFIG.
    - If the connector does not define explicit filesystem restrictions, this flag
      provides a global fallback to unrestricted behavior.
    """
    return is_truthy_env_var("KAIT_LOCAL_UNRESTRICTED_SANDBOX", default="false")


def _clone_filesystem_config(config: FileSystemConfig) -> FileSystemConfig:
    return FileSystemConfig(
        allowed_paths=list(config.allowed_paths or []),
        read_only=bool(config.read_only),
        unrestricted=bool(config.unrestricted),
        dangerous_actions=dict(config.dangerous_actions or {}),
        max_output_chars=getattr(config, "max_output_chars", None),
    )


def _process_env_cache_fingerprint() -> str:
    payload = "\0".join(
        (
            os.getenv("FILESYSTEM_CONFIG") or "",
            os.getenv("FILESYSTEM_ALLOWED_DIRECTORIES") or "",
        )
    )
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]



def _filesystem_config_cache_scope(context: dict[str, Any], *, unrestricted_fallback: bool) -> str | None:
    """Build a request-local cache key for DB-backed filesystem config lookup.

    The cache is intentionally request scoped (stored in tool execution context),
    and includes the DB-session identity so an explicit caller with a different
    session/scope cannot accidentally consume another scope's resolved policy.
    """
    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))
    if db is None or user_id is None:
        return None
    env_fingerprint = _process_env_cache_fingerprint()
    return (
        f"db:{id(db)}|user:{user_id}|unrestricted_fallback:{bool(unrestricted_fallback)}"
        f"|env:{env_fingerprint}"
    )


def _read_request_cached_filesystem_config(context: dict[str, Any], cache_scope: str | None) -> FileSystemConfig | None:
    if not cache_scope:
        return None

    for source in (context, _get_tool_context_safely()):
        cache = source.get(_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY) if isinstance(source, dict) else None
        if not isinstance(cache, dict):
            continue
        cached = cache.get(cache_scope)
        if isinstance(cached, FileSystemConfig):
            return _clone_filesystem_config(cached)
    return None


def _store_request_cached_filesystem_config(
    context: dict[str, Any],
    cache_scope: str | None,
    config: FileSystemConfig,
) -> FileSystemConfig:
    if not cache_scope:
        return config

    cached = _clone_filesystem_config(config)
    cache = context.get(_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY)
    if not isinstance(cache, dict):
        cache = {}
        context[_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY] = cache
    cache[cache_scope] = cached

    try:
        from kait_os_main.tools.tool_context import update_tool_execution_context

        tool_context = _get_tool_context_safely()
        tool_cache = tool_context.get(_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY) if isinstance(tool_context, dict) else None
        if not isinstance(tool_cache, dict):
            tool_cache = {}
        else:
            tool_cache = dict(tool_cache)
        tool_cache[cache_scope] = cached
        update_tool_execution_context({_FILESYSTEM_CONFIG_REQUEST_CACHE_KEY: tool_cache})
    except Exception:
        pass

    return _clone_filesystem_config(cached)


def _get_tool_context_safely() -> dict[str, Any]:
    try:
        from kait_os_main.tools.tool_context import get_tool_execution_context

        tool_context = get_tool_execution_context() or {}
        return tool_context if isinstance(tool_context, dict) else {}
    except Exception:
        return {}


def _coerce_optional_max_output_chars(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        coerced = int(value)
    except Exception:
        return None
    return max(MIN_FILESYSTEM_MAX_OUTPUT_CHARS, min(MAX_FILESYSTEM_MAX_OUTPUT_CHARS, coerced))


def parse_filesystem_config(value: Any) -> FileSystemConfig:
    if value is None:
        return FileSystemConfig()

    if isinstance(value, FileSystemConfig):
        return value

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return FileSystemConfig()
        value = parse_json_value(value)

    if not isinstance(value, dict):
        return FileSystemConfig()

    raw_allowed = (
        value.get("allowed_paths")
        or value.get("allowed_directories")
        or value.get("allowed_dirs")
        or value.get("allowed")
        or []
    )
    if isinstance(raw_allowed, str):
        raw_allowed = [raw_allowed]

    allowed_paths = normalize_paths(list(raw_allowed) if isinstance(raw_allowed, list) else [])

    read_only = coerce_bool_value(value.get("read_only", False), default=False)
    unrestricted = coerce_bool_value(
        value.get("unrestricted", value.get("allow_all_paths", value.get("disable_path_restrictions", False))),
        default=False,
    )
    if unrestricted:
        # unrestricted 모드에서는 allowed_paths를 저장/적용하지 않는다.
        allowed_paths = []

    normalized_actions = normalize_action_policies(value.get("dangerous_actions"))
    max_output_chars = _coerce_optional_max_output_chars(
        value.get("max_output_chars", value.get("default_max_output_chars"))
    )

    return FileSystemConfig(
        allowed_paths=allowed_paths,
        read_only=read_only,
        unrestricted=unrestricted,
        dangerous_actions=normalized_actions,
        max_output_chars=max_output_chars,
    )


def _has_explicit_filesystem_policy(value: Any) -> bool:
    """Return True when the filesystem source carries an explicit access policy.

    An explicit policy is present when:
    - The source is already a FileSystemConfig object (programmatic override), OR
    - The source dict contains unrestricted-related keys
      (``unrestricted``, ``allow_all_paths``, ``disable_path_restrictions``), OR
    - The source dict contains explicit allowed-paths keys
      (``allowed_paths``, ``allowed_directories``, ``allowed_dirs``, ``allowed``), including empty lists.

    When an explicit policy exists, the legacy ``KAIT_LOCAL_UNRESTRICTED_SANDBOX``
    env-var fallback must NOT override it.
    """
    if isinstance(value, FileSystemConfig):
        return True

    if value is None:
        return False

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return False
        try:
            value = parse_json_value(raw)
        except Exception:
            # Legacy allowed-directories fallback is not a full filesystem policy.
            # It must not block KAIT_LOCAL_UNRESTRICTED_SANDBOX from becoming
            # the safe local default when FILESYSTEM_CONFIG is absent.
            return False
        if isinstance(value, list):
            return False

    if isinstance(value, list):
        return False

    if not isinstance(value, dict):
        return False

    # Explicit unrestricted keys (regardless of their value)
    if any(
        key in value
        for key in (
            "unrestricted",
            "allow_all_paths",
            "disable_path_restrictions",
        )
    ):
        return True

    # Explicit restriction keys: setting allowed_paths IS a policy decision
    for key in ("allowed_paths", "allowed_directories", "allowed_dirs", "allowed"):
        paths = value.get(key)
        if paths is not None:
            if isinstance(paths, str) and paths.strip():
                return True
            # Presence of an explicit empty grant is deny-all, never fallback.
            if isinstance(paths, list):
                return True

    return False


def _apply_local_unrestricted_fallback(
    config: FileSystemConfig,
    source: Any,
    *,
    unrestricted_fallback: bool,
) -> FileSystemConfig:
    """Apply legacy runtime fallback only when caller did not choose explicit policy."""
    if not unrestricted_fallback:
        return config

    if _has_explicit_filesystem_policy(source):
        return config

    if config.unrestricted:
        return config

    return FileSystemConfig(
        allowed_paths=[],
        read_only=bool(getattr(config, "read_only", False)),
        unrestricted=True,
        dangerous_actions=dict(getattr(config, "dangerous_actions", {}) or {}),
        max_output_chars=getattr(config, "max_output_chars", None),
    )


def _parse_deprecated_allowed_directories(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []

        # 1. Try JSON parsing (canonical format)
        try:
            parsed = parse_json_value(raw)
            if isinstance(parsed, list):
                return normalize_paths(parsed)
        except Exception:
            pass

        # 2. Fallback: Comma/pathsep-separated or single string
        if "," in raw or os.pathsep in raw:
            split_by = "," if "," in raw else os.pathsep
            paths = [p.strip() for p in raw.split(split_by) if p.strip()]
            return normalize_paths(paths)

        # 3. Single path string
        return normalize_paths([raw])

    if isinstance(value, list):
        return normalize_paths(value)
    return []


def parse_legacy_allowed_directories(value: Any) -> list[str]:
    """Backward-compatible public alias for deprecated allowed-directories parsing."""
    return _parse_deprecated_allowed_directories(value)


def create_filesystem_policy_snapshot(config: FileSystemConfig) -> FileSystemPolicySnapshot:
    """Freeze normalized policy for long-running DB-detached filesystem work."""

    return FileSystemPolicySnapshot(
        allowed_paths=tuple(str(path) for path in config.allowed_paths),
        read_only=bool(config.read_only),
        unrestricted=bool(config.unrestricted),
        dangerous_actions=MappingProxyType(dict(config.dangerous_actions or {})),
        max_output_chars=config.max_output_chars,
    )


def filesystem_config_from_snapshot(snapshot: FileSystemPolicySnapshot) -> FileSystemConfig:
    """Project an immutable snapshot onto the existing provider contract."""

    return FileSystemConfig(
        allowed_paths=list(snapshot.allowed_paths),
        read_only=bool(snapshot.read_only),
        unrestricted=bool(snapshot.unrestricted),
        dangerous_actions=dict(snapshot.dangerous_actions),
        max_output_chars=snapshot.max_output_chars,
    )


class FileSystemPolicyResolutionError(RuntimeError):
    """Authenticated filesystem policy could not be verified."""


def _parse_verified_filesystem_config(value: object) -> FileSystemConfig:
    try:
        parsed = parse_json_value(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        raise FileSystemPolicyResolutionError("filesystem policy must be an object") from None
    if not isinstance(parsed, dict):
        raise FileSystemPolicyResolutionError("filesystem policy must be an object")
    selected_paths: list[str] | None = None
    for key in ("allowed_paths", "allowed_directories", "allowed_dirs", "allowed"):
        if key not in parsed:
            continue
        paths = parsed[key]
        paths = [paths] if isinstance(paths, str) else paths
        if not isinstance(paths, list) or any(
            not isinstance(path, str) or not path.strip() or not Path(path).expanduser().is_absolute()
            for path in paths
        ):
            raise FileSystemPolicyResolutionError("filesystem policy paths are invalid")
        if selected_paths is not None and paths != selected_paths:
            raise FileSystemPolicyResolutionError("filesystem policy path aliases are conflicting")
        selected_paths = paths
    # Presence owns the strict policy; the tolerant parser's truthy alias chain
    # must not reinterpret an explicit empty grant. Non-strict callers stay unchanged.
    parsed = {key: value for key, value in parsed.items() if key not in ("allowed_directories", "allowed_dirs", "allowed")}
    if selected_paths is not None:
        parsed["allowed_paths"] = selected_paths
    for key in ("unrestricted", "allow_all_paths", "disable_path_restrictions", "read_only"):
        if key in parsed and (
            not isinstance(parsed[key], (bool, int, str))
            or coerce_bool_value(parsed[key], default=None) is None
            or isinstance(parsed[key], int) and parsed[key] not in (0, 1)
        ):
            raise FileSystemPolicyResolutionError("filesystem policy flag is invalid")
    return parse_filesystem_config(parsed)


async def _load_verified_user_filesystem_config(context: dict[str, object]) -> FileSystemConfig:
    db = context.get("db")
    user_id = context.get("user_id")
    try:
        user_id = UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        raise FileSystemPolicyResolutionError("filesystem policy owner is missing") from None
    if db is None or not is_db_session_usable(db):
        raise FileSystemPolicyResolutionError("filesystem policy DB session is unusable")
    from kait_os_main.services.system.user_env_service import get_user_env_service

    try:
        values = await get_user_env_service().get_env_values(
            db=db, user_id=user_id,
            keys=("FILESYSTEM_CONFIG", "FILESYSTEM_ALLOWED_DIRECTORIES"),
            strict=True,
        )
        if not isinstance(values, dict):
            raise FileSystemPolicyResolutionError("filesystem policy response is invalid")
        raw = values.get("FILESYSTEM_CONFIG")
        if raw is not None:
            return _parse_verified_filesystem_config(raw)
        legacy = values.get("FILESYSTEM_ALLOWED_DIRECTORIES")
        if legacy is not None:
            if isinstance(legacy, str):
                raw_legacy = legacy.strip()
                if raw_legacy.startswith("["):
                    legacy = parse_json_value(raw_legacy)
                elif raw_legacy.startswith(("{", "\"")):
                    raise FileSystemPolicyResolutionError("filesystem legacy policy is invalid")
                else:
                    separator = "," if "," in raw_legacy else os.pathsep
                    legacy = [part.strip() for part in raw_legacy.split(separator) if part.strip()]
            return _parse_verified_filesystem_config({"allowed_paths": legacy})
        raise FileSystemPolicyResolutionError("filesystem policy is missing")
    except FileSystemPolicyResolutionError:
        raise
    except Exception:
        raise FileSystemPolicyResolutionError("filesystem policy DB verification failed") from None


async def load_filesystem_config(context: dict[str, Any] | None = None) -> FileSystemConfig:
    skip_category = isinstance(context, dict) and context.get("_skip_category_filesystem_scope") is True
    context = dict(context) if skip_category else _merge_tool_execution_context(context)
    frozen = context.get("_category_filesystem_scope_snapshot")
    if not skip_category:
        ambient = _get_tool_context_safely()
        ambient_frozen = ambient.get("_category_filesystem_scope_snapshot")
        if isinstance(ambient_frozen, dict) and str(ambient.get("user_id")) == str(context.get("user_id")):
            frozen = ambient_frozen
    if not skip_category and isinstance(frozen, dict):
        if frozen.get("user_id") is not None and str(frozen["user_id"]) != str(context.get("user_id")):
            raise FileSystemPolicyResolutionError("project filesystem policy owner mismatch")
        # Server-prepared execution snapshot wins over mutable request/env mirrors.
        return _parse_verified_filesystem_config(frozen["filesystem_config"])
    if context.get("_strict_filesystem_policy_resolution") is True:
        return await _load_verified_user_filesystem_config(context)
    policy_snapshot = get_policy_snapshot_payload(context, domain="filesystem")
    if isinstance(policy_snapshot, FileSystemPolicySnapshot):
        return filesystem_config_from_snapshot(policy_snapshot)
    unrestricted_override = _is_local_unrestricted_filesystem_enabled()

    if "filesystem_config" in context:
        raw = context.get("filesystem_config")
        return _apply_local_unrestricted_fallback(
            parse_filesystem_config(raw),
            raw,
            unrestricted_fallback=unrestricted_override,
        )

    if "filesystem_config_json" in context:
        raw = context.get("filesystem_config_json")
        return _apply_local_unrestricted_fallback(
            parse_filesystem_config(raw),
            raw,
            unrestricted_fallback=unrestricted_override,
        )

    cached_value = get_cached_user_env_value(context, "FILESYSTEM_CONFIG")
    if cached_value:
        return _apply_local_unrestricted_fallback(
            parse_filesystem_config(cached_value),
            cached_value,
            unrestricted_fallback=unrestricted_override,
        )

    cached_deprecated = get_cached_user_env_value(context, "FILESYSTEM_ALLOWED_DIRECTORIES")
    if cached_deprecated:
        return _apply_local_unrestricted_fallback(
            FileSystemConfig(allowed_paths=_parse_deprecated_allowed_directories(cached_deprecated)),
            cached_deprecated,
            unrestricted_fallback=unrestricted_override,
        )

    cache_scope = _filesystem_config_cache_scope(context, unrestricted_fallback=unrestricted_override)
    request_cached = _read_request_cached_filesystem_config(context, cache_scope)
    if request_cached is not None:
        return request_cached

    db = context.get("db")
    user_id = coerce_user_identifier(context.get("user_id"))

    if db is not None and user_id is not None:
        if not is_db_session_usable(db):
            import logging as _log
            _log.getLogger(__name__).warning(
                "Skipping DB filesystem config lookup: session transaction is in invalid state for user %s",
                context.get("user_id"),
            )
        else:
            try:
                from kait_os_main.services.system.user_env_service import get_user_env_service

                env_service = get_user_env_service()
                get_env_values = getattr(env_service, "get_env_values", None)
                if callable(get_env_values):
                    env_values = await get_env_values(
                        db=db,
                        user_id=user_id,
                        keys=("FILESYSTEM_CONFIG", "FILESYSTEM_ALLOWED_DIRECTORIES"),
                    )
                    raw = env_values.get("FILESYSTEM_CONFIG") if isinstance(env_values, dict) else None
                    deprecated_value = (
                        env_values.get("FILESYSTEM_ALLOWED_DIRECTORIES") if isinstance(env_values, dict) else None
                    )
                else:
                    raw = await env_service.get_env(db=db, user_id=user_id, key="FILESYSTEM_CONFIG")
                    deprecated_value = None
                    if not raw:
                        deprecated_value = await env_service.get_env(
                            db=db,
                            user_id=user_id,
                            key="FILESYSTEM_ALLOWED_DIRECTORIES",
                        )

                if raw:
                    resolved = _apply_local_unrestricted_fallback(
                        parse_filesystem_config(raw),
                        raw,
                        unrestricted_fallback=unrestricted_override,
                    )
                    return _store_request_cached_filesystem_config(context, cache_scope, resolved)

                if deprecated_value:
                    resolved = _apply_local_unrestricted_fallback(
                        FileSystemConfig(allowed_paths=_parse_deprecated_allowed_directories(deprecated_value)),
                        deprecated_value,
                        unrestricted_fallback=unrestricted_override,
                    )
                    return _store_request_cached_filesystem_config(context, cache_scope, resolved)
            except Exception as e:
                import logging as _log
                _log.getLogger(__name__).warning("Failed to load filesystem config from DB for user %s: %s", context.get("user_id"), e)


    env_value = os.getenv("FILESYSTEM_CONFIG")
    if env_value:
        resolved = _apply_local_unrestricted_fallback(
            parse_filesystem_config(env_value),
            env_value,
            unrestricted_fallback=unrestricted_override,
        )
        return _store_request_cached_filesystem_config(context, cache_scope, resolved)

    deprecated_env = os.getenv("FILESYSTEM_ALLOWED_DIRECTORIES")
    if deprecated_env:
        resolved = _apply_local_unrestricted_fallback(
            FileSystemConfig(allowed_paths=_parse_deprecated_allowed_directories(deprecated_env)),
            deprecated_env,
            unrestricted_fallback=unrestricted_override,
        )
        return _store_request_cached_filesystem_config(context, cache_scope, resolved)

    resolved = _apply_local_unrestricted_fallback(
        FileSystemConfig(),
        source=None,
        unrestricted_fallback=unrestricted_override,
    )
    return _store_request_cached_filesystem_config(context, cache_scope, resolved)
