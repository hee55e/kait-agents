from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, cast

from kait_os_main.utils.json_utils import clone_json_value

from .tool_aliases import build_request_scoped_custom_tool_names, coerce_aliases, resolve_tool_lookup_candidates


def _resolve_profile_hooks() -> tuple[Any | None, Any | None]:
    try:
        from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
        from kait_os_main.tools.tool_policy import should_skip_loading_manual

        return get_active_capability_profile(), should_skip_loading_manual
    except ImportError:
        return None, None


def set_request_custom_tools(
    custom_tools: list[dict[str, Any]] | None,
    *,
    get_request_manuals,
    set_request_manuals,
    logger: logging.Logger,
) -> None:
    """Merge request custom tools into request-scoped manuals."""
    if not custom_tools:
        return

    try:
        active_profile, should_skip_loading_manual = _resolve_profile_hooks()
        custom_manuals: dict[str, dict[str, Any]] = {}

        for tool in custom_tools:
            name = tool.get("name")
            if not name:
                logger.warning("Custom tool missing name, skipping")
                continue

            if active_profile and should_skip_loading_manual:
                if should_skip_loading_manual(tool, tool_name=name, profile=active_profile):
                    logger.info("[UTCP] Skipping request custom tool '%s' by profile '%s'", name, active_profile.name)
                    continue

            names = build_request_scoped_custom_tool_names(name)
            for alias_name in names:
                custom_manuals[alias_name] = cast(dict[str, Any], clone_json_value(tool))

        merged = {**get_request_manuals(), **custom_manuals}
        set_request_manuals(merged)
        logger.info("[UTCP] Set %s custom tools for this request", len(custom_tools))
    except Exception as e:
        logger.error("[UTCP] Failed to set custom tools: %s", e, exc_info=True)


def _normalize_lookup_alias(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    alias = value.strip()
    return alias or None


def _sanitize_connector_tool_name(value: Any) -> str | None:
    raw = _normalize_lookup_alias(value)
    if not raw:
        return None
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", raw)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        return None
    if not cleaned[0].isalpha():
        cleaned = f"tool_{cleaned}"
    return cleaned.lower()


def sanitize_connector_tool_name(value: Any) -> str | None:
    """Return the canonical sanitized MCP tool suffix."""
    return _sanitize_connector_tool_name(value)


def _connector_alias_prefix(connector_id: Any) -> str | None:
    connector = _normalize_lookup_alias(connector_id)
    if not connector:
        return None
    if connector.startswith("user-mcp-"):
        connector = connector.replace("user-mcp-", "").rsplit("-", 1)[0]
    prefix = connector.replace("-", "_")
    prefix = re.sub(r"[^a-zA-Z0-9_]", "_", prefix)
    prefix = re.sub(r"_+", "_", prefix).strip("_")
    return prefix.lower() or None


def build_connector_alias_prefix(connector_id: Any) -> str | None:
    """Return the canonical connector-owned MCP tool prefix."""
    return _connector_alias_prefix(connector_id)


def _build_connector_tool_alias(connector_id: Any, tool_name: Any) -> str | None:
    prefix = _connector_alias_prefix(connector_id)
    sanitized_tool = _sanitize_connector_tool_name(tool_name)
    if not prefix or not sanitized_tool:
        return None
    return f"{prefix}_{sanitized_tool}"


def build_connector_tool_alias(connector_id: Any, tool_name: Any) -> str | None:
    """Return the canonical connector-owned MCP tool name."""
    return _build_connector_tool_alias(connector_id, tool_name)


def _iter_user_tool_lookup_aliases(canonical_name: str, tool_data: dict[str, Any]) -> list[str]:
    """Return legacy/display aliases that should resolve to a canonical user tool.

    MCP tools are stored as regular UserTool/UTCP manuals, but UI and legacy rows
    may still refer to the provider-native MCP name (``original_tool_name`` /
    ``target_tool_name``) or connector-scoped generated name
    (``{connector_id}_{original_tool_name}``).  Those aliases must remain
    lookup-only; the canonical persisted binding owner stays ``UserTool.name``.
    """
    aliases: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        alias = _normalize_lookup_alias(value)
        if not alias or alias == canonical_name or alias in seen:
            return
        seen.add(alias)
        aliases.append(alias)

    add(tool_data.get("name"))
    if canonical_name.startswith("mcp_"):
        # Legacy MCP converter names used mcp_{server}_{tool}; connector-owned
        # rows now use {server}_{tool}. Keep this as a lookup alias so old
        # persisted user tools still satisfy newer processor.allowed_tools rows.
        add(canonical_name.removeprefix("mcp_"))
    for alias in coerce_aliases(tool_data.get("aliases")) or []:
        add(alias)

    metadata = tool_data.get("metadata") if isinstance(tool_data.get("metadata"), dict) else {}
    provider = tool_data.get("tool_provider") if isinstance(tool_data.get("tool_provider"), dict) else {}
    provider_config = provider.get("config") if isinstance(provider.get("config"), dict) else {}

    connector_id = metadata.get("connector_id")
    mcp_servers = provider_config.get("mcpServers") if isinstance(provider_config.get("mcpServers"), dict) else {}
    if not connector_id and len(mcp_servers) == 1:
        connector_id = next(iter(mcp_servers.keys()))

    if metadata.get("system_tool_ref") is True:
        # Connector-created system refs already use the package-owned system tool
        # name as their canonical binding.  Do not mint connector-prefixed aliases
        # such as ``openai_sora_generate_video`` or
        # ``byteplus_modelark_byteplus_modelark_create_video_task``; those aliases
        # are for provider-native MCP tool names, not system UTCP references.
        return aliases

    for raw_tool_name in (
        metadata.get("original_tool_name"),
        metadata.get("original_name"),
        provider_config.get("target_tool_name"),
        provider_config.get("tool_name"),
    ):
        add(raw_tool_name)
        add(_build_connector_tool_alias(connector_id, raw_tool_name))

    return aliases


def _alias_conflicts_with_system_tool(alias: str) -> bool:
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        if alias in (lazy_registry.metadata_registry or {}):
            return True
        resolved = lazy_registry.resolve_tool_name(alias)
        return bool(resolved)
    except Exception:
        return False


def _metadata_dict(tool_data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(tool_data, dict):
        return {}
    metadata = tool_data.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _load_system_category_manual(tool_name: str, logger: logging.Logger) -> dict[str, Any] | None:
    """Load a package-owned system UTCP manual without consulting request/user scope.

    UserTool rows created by REST connectors can be binding markers for existing
    system tools.  The trusted execution definition must come from
    ``utcp/categories``; request-scoped or user/custom manuals are not authority.
    """
    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry

        lazy_registry._ensure_initialized()
        canonical_name = lazy_registry.resolve_tool_name(tool_name) or tool_name
        metadata = (lazy_registry.metadata_registry or {}).get(canonical_name)
        if metadata is None:
            return None

        file_path = getattr(metadata, "file_path", None)
        if not file_path:
            return None

        categories_root = (Path(__file__).resolve().parents[1] / "utcp" / "categories").resolve()
        resolved_path = Path(str(file_path)).resolve()
        try:
            resolved_path.relative_to(categories_root)
        except ValueError:
            logger.warning(
                "[UTCP] User tool '%s' claims system_tool_ref but resolves outside system categories: %s",
                tool_name,
                file_path,
            )
            return None

        manual = lazy_registry.load_implementation(canonical_name)
        return cast(dict[str, Any], clone_json_value(manual)) if isinstance(manual, dict) else None
    except Exception as exc:
        logger.warning("[UTCP] Failed to resolve system tool ref '%s': %s", tool_name, exc)
        return None


def _coerce_trusted_system_tool_ref(
    tool_name: str,
    tool_data: dict[str, Any],
    logger: logging.Logger,
) -> dict[str, Any] | None:
    """Return a trusted system manual for connector-created system-tool refs.

    Arbitrary UserTool definitions are not allowed to execute ``native``/shell-like
    providers.  A connector-created ``system_tool_ref`` is different: the user row
    is only a binding/visibility marker for a package-owned system manual.  To keep
    that boundary safe, this function ignores the DB-stored execution provider and
    rehydrates the manual from ``utcp/categories`` after checking the connector
    metadata matches.
    """
    user_metadata = _metadata_dict(tool_data)
    if user_metadata.get("system_tool_ref") is not True:
        return None

    connector_id = str(user_metadata.get("connector_id") or "").strip()
    original_tool_name = str(user_metadata.get("original_tool_name") or tool_name or "").strip()
    if not connector_id:
        logger.warning("[UTCP] Skipping system tool ref '%s' without connector_id", tool_name)
        return None
    if original_tool_name and original_tool_name != tool_name:
        logger.warning(
            "[UTCP] Skipping system tool ref '%s' with mismatched original_tool_name '%s'",
            tool_name,
            original_tool_name,
        )
        return None

    system_manual = _load_system_category_manual(tool_name, logger)
    if not system_manual:
        logger.warning("[UTCP] Skipping system tool ref '%s' because the system manual is missing", tool_name)
        return None

    system_metadata = _metadata_dict(system_manual)
    if str(system_metadata.get("connector_id") or "").strip() != connector_id:
        logger.warning(
            "[UTCP] Skipping system tool ref '%s' because connector_id does not match system manual",
            tool_name,
        )
        return None

    trusted_manual = cast(dict[str, Any], clone_json_value(system_manual))
    trusted_manual["name"] = tool_name

    # Preserve DB row identity/projection metadata without trusting DB execution fields.
    for key in ("_source", "_tool_id", "_user_id", "_display_name", "_output_type"):
        if key in tool_data:
            trusted_manual[key] = tool_data[key]

    merged_metadata = dict(system_metadata)
    for key in (
        "system_tool_ref",
        "source",
        "auto_generated",
        "original_tool_name",
        "connector_display_name",
    ):
        if key in user_metadata:
            merged_metadata[key] = user_metadata[key]
    merged_metadata["connector_id"] = connector_id
    if user_metadata.get("connector_type"):
        merged_metadata.setdefault("connector_type", user_metadata.get("connector_type"))
    merged_metadata["system_tool_ref"] = True
    trusted_manual["metadata"] = merged_metadata
    return trusted_manual


def _attach_unique_user_tool_aliases(
    loaded: dict[str, dict[str, Any]],
    alias_candidates: dict[str, set[str]],
    *,
    logger: logging.Logger,
) -> None:
    for alias, owners in alias_candidates.items():
        if alias in loaded:
            continue
        if _alias_conflicts_with_system_tool(alias):
            logger.debug("[UTCP] Skipping user tool alias '%s' because it conflicts with a system tool", alias)
            continue
        if len(owners) != 1:
            logger.warning(
                "[UTCP] Skipping ambiguous user tool alias '%s' for canonical tools: %s",
                alias,
                sorted(owners),
            )
            continue
        owner = next(iter(owners))
        manual = loaded.get(owner)
        if manual:
            loaded[alias] = cast(dict[str, Any], clone_json_value(manual))


def _normalize_db_user_tool_manual(
    tool_name: str,
    tool_data: dict[str, Any],
    *,
    is_unsafe_provider,
    logger: logging.Logger,
) -> dict[str, Any] | None:
    trusted_system_ref = _coerce_trusted_system_tool_ref(tool_name, tool_data, logger)
    if trusted_system_ref is not None:
        return trusted_system_ref

    if is_unsafe_provider(tool_data):
        logger.warning("Skipping unsafe user tool: %s", tool_name)
        return None

    normalized_tool = cast(dict[str, Any], clone_json_value(tool_data))
    _normalize_user_tool_execution_location(tool_name, normalized_tool, logger)
    return normalized_tool


async def load_fresh_db_user_tool_manuals_for_names(
    db,
    user_id,
    tool_names: list[str],
) -> dict[str, dict[str, Any]]:
    """Read and normalize active DB user manuals without the process-local catalog cache."""
    if not db or not user_id or not tool_names:
        return {}

    from kait_os_main.config.provider_contract import is_unsafe_provider
    from kait_os_main.crud.user.crud_user_tools import get_active_user_tools_as_utcp

    requested_candidates: set[str] = set()
    for name in tool_names:
        if isinstance(name, str) and name.strip():
            requested_candidates.update(resolve_tool_lookup_candidates(name))
    if not requested_candidates:
        return {}

    db_tools = await get_active_user_tools_as_utcp(db, user_id)
    selected: dict[str, dict[str, Any]] = {}
    alias_candidates: dict[str, set[str]] = {}
    for tool_name, tool_data in db_tools.items():
        if not isinstance(tool_data, dict):
            continue
        raw_aliases = _iter_user_tool_lookup_aliases(tool_name, tool_data)
        if requested_candidates.isdisjoint({tool_name, *raw_aliases}):
            continue
        normalized_tool = _normalize_db_user_tool_manual(
            tool_name,
            tool_data,
            is_unsafe_provider=is_unsafe_provider,
            logger=logging.getLogger(__name__),
        )
        if normalized_tool is None:
            continue
        selected[tool_name] = normalized_tool
        for alias in _iter_user_tool_lookup_aliases(tool_name, normalized_tool):
            alias_candidates.setdefault(alias, set()).add(tool_name)

    _attach_unique_user_tool_aliases(selected, alias_candidates, logger=logging.getLogger(__name__))
    return selected


async def _load_db_user_tools(db, user_id, *, is_unsafe_provider, logger: logging.Logger) -> dict[str, dict[str, Any]]:
    if not db:
        return {}

    from kait_os_main.tools.user_tool_catalog_cache import get_active_user_tool_catalog_manuals

    db_tools = await get_active_user_tool_catalog_manuals(db, user_id)
    loaded: dict[str, dict[str, Any]] = {}
    alias_candidates: dict[str, set[str]] = {}

    for tool_name, tool_data in db_tools.items():
        normalized_tool = _normalize_db_user_tool_manual(
            tool_name,
            tool_data,
            is_unsafe_provider=is_unsafe_provider,
            logger=logger,
        )
        if normalized_tool is None:
            continue

        loaded[tool_name] = normalized_tool
        for alias in _iter_user_tool_lookup_aliases(tool_name, normalized_tool):
            alias_candidates.setdefault(alias, set()).add(tool_name)

    _attach_unique_user_tool_aliases(loaded, alias_candidates, logger=logger)

    if loaded:
        logger.info("[UTCP] Loaded %s database user tools/aliases: %s", len(loaded), list(loaded.keys()))
    return loaded


def _normalize_user_tool_execution_location(
    tool_name: str,
    tool_data: dict[str, Any],
    logger: logging.Logger,
    *,
    provider_type_key: str = "tool_provider",
    provider_type_value: str = "mcp",
) -> None:
    if "execution_location" in tool_data:
        return

    tool_data["execution_location"] = "server"
    provider_config = tool_data.get(provider_type_key, {})
    provider_type = (
        provider_config.get("provider_type", "")
        if isinstance(provider_config, dict)
        else str(provider_config)
    )
    if provider_type == provider_type_value:
        logger.debug("[UTCP] MCP tool '%s' set to server execution", tool_name)


async def _load_file_user_tools(user_id, *, is_unsafe_provider, logger: logging.Logger) -> dict[str, dict[str, Any]]:
    try:
        from kait_os_main.services.data.user_storage import user_storage_service

        file_tools = await user_storage_service.load_user_tools(str(user_id))
    except Exception as e:
        logger.warning("Could not load file-based user tools: %s", e)
        return {}

    loaded: dict[str, dict[str, Any]] = {}
    alias_candidates: dict[str, set[str]] = {}
    for tool in file_tools:
        tool_name = tool.get("name")
        if not tool_name:
            continue

        if is_unsafe_provider(tool):
            logger.warning("Skipping unsafe user file tool: %s", tool_name)
            continue

        normalized_tool = cast(dict[str, Any], clone_json_value(tool))
        _normalize_user_tool_execution_location(tool_name, normalized_tool, logger, provider_type_key="provider")
        loaded[tool_name] = normalized_tool
        for alias in _iter_user_tool_lookup_aliases(tool_name, normalized_tool):
            alias_candidates.setdefault(alias, set()).add(tool_name)

    _attach_unique_user_tool_aliases(loaded, alias_candidates, logger=logger)

    if loaded:
        logger.info("[UTCP] Loaded %s file-based user tools/aliases: %s", len(loaded), list(loaded.keys()))
    return loaded


def _filter_user_tools_by_profile(user_tools: dict[str, dict[str, Any]], *, logger: logging.Logger) -> dict[str, dict[str, Any]]:
    try:
        from kait_os_main.core.permissions.capability_profile import get_active_capability_profile
        from kait_os_main.tools.tool_policy import should_skip_loading_manual

        active_profile = get_active_capability_profile()
    except Exception as e:
        logger.debug("Profile filtering skipped: %s", e)
        return user_tools

    filtered: dict[str, dict[str, Any]] = {}
    for tool_name, tool_data in user_tools.items():
        if should_skip_loading_manual(tool_data, tool_name=tool_name, profile=active_profile):
            logger.info("[UTCP] Skipping user tool '%s' by profile '%s'", tool_name, active_profile.name)
            continue
        filtered[tool_name] = tool_data
    return filtered


async def seed_request_user_utcp_manuals_for_names(
    db,
    user_id,
    tool_names: list[str],
    *,
    set_request_manuals,
    is_unsafe_provider,
    logger: logging.Logger,
    get_request_manuals=None,
) -> int:
    """Lazy-seed only requested user-tool manuals into request scope.

    This is the runtime binding path.  It reuses the same catalog normalization
    owner as full merge, but only materializes manuals that are actually requested
    by ``allowed_tools``/binding.  The expensive DB read is served by
    ``user_tool_catalog_cache``; the request snapshot receives only selected
    manuals.
    """
    if not db or not user_id or not tool_names:
        return 0

    try:
        requested_candidates: set[str] = set()
        for name in tool_names:
            if not isinstance(name, str) or not name.strip():
                continue
            requested_candidates.update(resolve_tool_lookup_candidates(name))

        if not requested_candidates:
            return 0

        from kait_os_main.tools.user_tool_catalog_cache import get_active_user_tool_catalog_manuals

        db_tools = await get_active_user_tool_catalog_manuals(db, user_id)
        selected: dict[str, dict[str, Any]] = {}
        alias_candidates: dict[str, set[str]] = {}

        for tool_name, tool_data in db_tools.items():
            raw_aliases = _iter_user_tool_lookup_aliases(tool_name, tool_data if isinstance(tool_data, dict) else {})
            row_names = {tool_name, *raw_aliases}
            if requested_candidates.isdisjoint(row_names):
                continue

            normalized_tool = _normalize_db_user_tool_manual(
                tool_name,
                tool_data,
                is_unsafe_provider=is_unsafe_provider,
                logger=logger,
            )
            if normalized_tool is None:
                continue

            selected[tool_name] = normalized_tool
            for alias in _iter_user_tool_lookup_aliases(tool_name, normalized_tool):
                alias_candidates.setdefault(alias, set()).add(tool_name)

        _attach_unique_user_tool_aliases(selected, alias_candidates, logger=logger)

        file_user_tools = await _load_file_user_tools(user_id, is_unsafe_provider=is_unsafe_provider, logger=logger)
        if file_user_tools:
            for candidate in sorted(requested_candidates):
                manual = file_user_tools.get(candidate)
                if isinstance(manual, dict):
                    selected[candidate] = cast(dict[str, Any], clone_json_value(manual))

        if selected:
            selected = _filter_user_tools_by_profile(selected, logger=logger)

        if not selected:
            logger.debug(
                "[UTCP] No requested user tool manuals found in catalog: requested=%s",
                sorted(requested_candidates),
            )
            return 0

        existing_manuals: dict[str, dict[str, Any]] = {}
        if callable(get_request_manuals):
            try:
                existing = get_request_manuals()
                existing_manuals = existing if isinstance(existing, dict) else {}
            except Exception as exc:
                logger.debug("[UTCP] Existing request manuals unavailable during lazy user seed: %s", exc)

        set_request_manuals({**existing_manuals, **selected})
        logger.info(
            "[UTCP] Lazy-seeded %s requested user tools into request scope: %s",
            len(selected),
            sorted(selected.keys()),
        )
        return len(selected)
    except Exception as e:
        logger.error("Error lazy-seeding requested user UTCP manuals: %s", e, exc_info=True)
        return 0


async def merge_user_utcp_manuals(
    db,
    user_id,
    ai_instance_id,
    processor_id: str | None = None,
    *,
    set_request_manuals,
    is_unsafe_provider,
    logger: logging.Logger,
    get_request_manuals=None,
) -> int:
    """Merge user UTCP manuals from the catalog read-model into request scope.

    Storage authority stays in ``user_tools``.  Expensive user catalog/manual
    reads are owned by ``tools.user_tool_catalog_cache``; this function only
    materializes the per-request execution snapshot after safety/profile filtering.

    Old MCP behavior relied on request custom tools surviving user-tool preflight.
    Replacing the whole request registry here can erase MCP tools that were just
    converted/registered for this turn before LLM binding.
    """
    _ = ai_instance_id, processor_id
    if not user_id:
        set_request_manuals({})
        return 0

    try:
        user_tools: dict[str, dict[str, Any]] = {}
        user_tools.update(await _load_db_user_tools(db, user_id, is_unsafe_provider=is_unsafe_provider, logger=logger))
        user_tools.update(await _load_file_user_tools(user_id, is_unsafe_provider=is_unsafe_provider, logger=logger))

        if user_tools:
            user_tools = _filter_user_tools_by_profile(user_tools, logger=logger)

        existing_manuals: dict[str, dict[str, Any]] = {}
        if callable(get_request_manuals):
            try:
                existing = get_request_manuals()
                existing_manuals = existing if isinstance(existing, dict) else {}
            except Exception as exc:
                logger.debug("[UTCP] Existing request manuals unavailable during user merge: %s", exc)

        merged_manuals = {**existing_manuals, **user_tools}
        set_request_manuals(merged_manuals)
        logger.info("[UTCP] Total user tools loaded: %s", len(user_tools))
        if user_tools:
            logger.info("[UTCP] All user tool names: %s", list(user_tools.keys()))
        return len(user_tools)
    except Exception as e:
        logger.error("Error loading user UTCP manuals: %s", e, exc_info=True)
        return 0
