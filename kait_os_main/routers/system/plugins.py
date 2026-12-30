# routers/system/plugins.py
"""
Plugin Management Router

플러그인 발견, 로드, 관리를 위한 API 엔드포인트.
Handler, Direct, Filter 및 LLM Provider 플러그인을 지원합니다.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from kait_os_main.core.plugins.contracts import validate_plugin_manifest
from kait_os_main.core.plugins.runtime_loader import get_runtime_plugin_search_roots
from kait_os_main.core.plugins.runtime_refresh import (
    refresh_runtime_plugins_for_app,
    sync_context_filters_for_app,
)
from kait_os_main.routers.dependencies import require_admin

from .plugins_registry_access import (
    PluginInfo,
    _get_binder_registry,
    _get_connector_handler_registry,
    _get_connector_registry,
    _get_edge_registry,
    _get_filter_registry,
    _get_handler_registry,
    _get_node_registry,
    _get_segment_registry,
    _get_session_registry,
    extract_connector_info,
    extract_plugin_info,
    extract_segment_info,
    get_direct_registries,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/plugins")


# =============================================================================
# Models
# =============================================================================


class PluginPathRequest(BaseModel):
    """Request to add a plugin path."""

    path: str


class PluginPathResponse(BaseModel):
    """Response for plugin path operations."""

    success: bool
    message: str
    discovered: int = 0
    synced_filters: int = 0
    seeded_filters: int = 0


class PluginsResponse(BaseModel):
    """Response containing all plugins."""

    handlers: list[PluginInfo]
    directs: list[PluginInfo]
    filters: list[PluginInfo]


class PluginPathsResponse(BaseModel):
    """Response containing registered plugin paths."""

    paths: list[str]


# =============================================================================
# Plugin Paths Management
# =============================================================================


_admitted_plugin_roots: list[str] = []


def _require_admin_actor(current_user: Any) -> None:
    """Keep direct endpoint calls fail-closed in addition to FastAPI dependency resolution."""
    if not bool(getattr(current_user, "is_admin", False)):
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_admitted_plugin_root(raw_path: str) -> Path:
    """Resolve one manifest-backed plugin root under an operator-configured runtime root."""
    candidate = Path(raw_path).expanduser()
    if not candidate.exists():
        raise HTTPException(status_code=400, detail=f"Path does not exist: {candidate}")
    if not candidate.is_dir():
        raise HTTPException(status_code=400, detail=f"Path is not a directory: {candidate}")

    resolved = candidate.resolve()
    trusted_roots = get_runtime_plugin_search_roots()
    if not any(_is_within(resolved, root.resolve()) for root in trusted_roots):
        raise HTTPException(
            status_code=403,
            detail="Plugin path is outside configured runtime plugin roots",
        )

    _manifest, issues = validate_plugin_manifest(resolved)
    errors = [issue.to_dict() for issue in issues if issue.level == "error"]
    if errors:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Plugin manifest validation failed before runtime admission",
                "issues": errors,
            },
        )
    return resolved


async def _sync_context_filters_after_plugin_refresh(http_request: Request | None) -> tuple[int, int]:
    """Rebuild ContextBuilder filter snapshot and auto-seed DB defaults after plugin discovery."""
    app = getattr(http_request, "app", None) if http_request is not None else None
    return await sync_context_filters_for_app(app, log=logger)


def _safe_list_plugins(
    registry_getter: Callable[[], Any],
    *,
    list_fn: Callable[[Any], list[str]],
    extractor: Callable[[Any, str], PluginInfo],
    on_error: str,
) -> list[PluginInfo]:
    try:
        registry = registry_getter()
        if not registry:
            return []
        return [extractor(registry, type_name) for type_name in list_fn(registry)]
    except Exception as exc:
        logger.warning("%s: %s", on_error, exc)
        return []


def _list_types(registry: Any) -> list[str]:
    return list(registry.list_types())


def _list_connector_ids(registry: Any) -> list[str]:
    return list(registry.list_connector_ids())


def _extract_plain_plugin(registry: Any, type_name: str) -> PluginInfo:
    return extract_plugin_info(registry, type_name)


def _extract_segment_plugin(registry: Any, type_name: str) -> PluginInfo:
    return extract_segment_info(registry, type_name)


def _extract_connector_plugin(registry: Any, connector_id: str) -> PluginInfo:
    return extract_connector_info(registry, connector_id)


def _list_direct_plugins_payload() -> list[PluginInfo]:
    try:
        results: list[PluginInfo] = []
        for category, registry in get_direct_registries().items():
            for type_name in registry.list_types():
                results.append(extract_plugin_info(registry, type_name, category_override=category))
        return results
    except Exception as exc:
        logger.warning("Failed to list directs: %s", exc)
        return []


# =============================================================================
# Endpoints
# =============================================================================


@router.get("/", response_model=PluginsResponse)
async def list_plugins():
    """List all registered plugins across all categories."""
    handlers = _safe_list_plugins(
        _get_handler_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list handlers",
    )

    directs = _list_direct_plugins_payload()

    filters = _safe_list_plugins(
        _get_filter_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list filters",
    )

    return PluginsResponse(handlers=handlers, directs=directs, filters=filters)


@router.get("/handlers", response_model=list[PluginInfo])
async def list_handler_plugins():
    return _safe_list_plugins(
        _get_handler_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list handlers",
    )


@router.get("/directs", response_model=list[PluginInfo])
async def list_direct_plugins():
    return _list_direct_plugins_payload()


@router.get("/nodes", response_model=list[PluginInfo])
async def list_node_plugins():
    return _safe_list_plugins(
        _get_node_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list nodes",
    )


@router.get("/edges", response_model=list[PluginInfo])
async def list_edge_plugins():
    return _safe_list_plugins(
        _get_edge_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list edges",
    )


@router.get("/sessions", response_model=list[PluginInfo])
async def list_session_plugins():
    return _safe_list_plugins(
        _get_session_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list sessions",
    )


@router.get("/binders", response_model=list[PluginInfo])
async def list_binder_plugins():
    return _safe_list_plugins(
        _get_binder_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list binders",
    )


@router.get("/segments", response_model=list[PluginInfo])
async def list_segment_plugins():
    return _safe_list_plugins(
        _get_segment_registry,
        list_fn=_list_types,
        extractor=_extract_segment_plugin,
        on_error="Failed to list segments",
    )


@router.get("/connector-handlers", response_model=list[PluginInfo])
async def list_connector_handler_plugins():
    return _safe_list_plugins(
        _get_connector_handler_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list connector handlers",
    )


@router.get("/connectors", response_model=list[PluginInfo])
async def list_connector_plugins():
    return _safe_list_plugins(
        _get_connector_registry,
        list_fn=_list_connector_ids,
        extractor=_extract_connector_plugin,
        on_error="Failed to list connectors",
    )


@router.get("/filters", response_model=list[PluginInfo])
async def list_filter_plugins():
    return _safe_list_plugins(
        _get_filter_registry,
        list_fn=_list_types,
        extractor=_extract_plain_plugin,
        on_error="Failed to list filters",
    )


@router.post("/paths", response_model=PluginPathResponse)
async def add_plugin_path(
    request: PluginPathRequest,
    http_request: Request,
    current_user: Any = Depends(require_admin),
):
    """Admit one validated plugin root from an operator-configured runtime root."""
    _require_admin_actor(current_user)
    path = _resolve_admitted_plugin_root(request.path)

    result = await refresh_runtime_plugins_for_app(
        app=getattr(http_request, "app", None),
        roots=[str(path)],
        discovered_roots=[path],
        sync_context_filters=True,
        log=logger,
    )
    if result.report.error_count > 0 or result.report.loaded_plugin_count != 1:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Plugin runtime admission failed",
                "report": result.report.to_dict(),
            },
        )

    normalized_path = str(path)
    if normalized_path not in _admitted_plugin_roots:
        _admitted_plugin_roots.append(normalized_path)

    return PluginPathResponse(
        success=True,
        message=f"Added validated plugin root: {path}",
        discovered=result.discovered,
        synced_filters=result.synced_filters,
        seeded_filters=result.seeded_filters,
    )


@router.get("/paths", response_model=PluginPathsResponse)
async def list_plugin_paths(current_user: Any = Depends(require_admin)):
    """List configured and dynamically admitted plugin roots (admin only)."""
    _require_admin_actor(current_user)
    configured_roots = [str(path) for path in get_runtime_plugin_search_roots() if path.exists()]
    return PluginPathsResponse(paths=sorted(set([*configured_roots, *_admitted_plugin_roots])))


@router.post("/refresh", response_model=PluginPathResponse)
async def refresh_plugins(
    http_request: Request,
    current_user: Any = Depends(require_admin),
):
    """Refresh plugins from all configured runtime roots (admin only)."""
    _require_admin_actor(current_user)
    result = await refresh_runtime_plugins_for_app(
        app=getattr(http_request, "app", None),
        sync_context_filters=True,
        log=logger,
    )

    return PluginPathResponse(
        success=True,
        message="Plugins refreshed",
        discovered=result.discovered,
        synced_filters=result.synced_filters,
        seeded_filters=result.seeded_filters,
    )


def _resolve_plugin_registry(plugin_type: str, type_name: str) -> tuple[Any, str]:
    if plugin_type == "handlers":
        return _get_handler_registry(), type_name
    if plugin_type == "filters":
        return _get_filter_registry(), type_name
    if plugin_type == "edges":
        return _get_edge_registry(), type_name
    if plugin_type == "sessions":
        return _get_session_registry(), type_name
    if plugin_type == "binders":
        return _get_binder_registry(), type_name

    if plugin_type != "directs":
        raise HTTPException(status_code=400, detail=f"Invalid plugin type: {plugin_type}")

    resolved_type_name = type_name
    category = None
    if ":" in type_name:
        category, resolved_type_name = type_name.split(":", 1)

    registries = get_direct_registries()
    if category:
        return registries.get(category), resolved_type_name

    for candidate in registries.values():
        if candidate and resolved_type_name in candidate:
            return candidate, resolved_type_name

    return None, resolved_type_name


@router.get("/{plugin_type}/{type_name}")
async def get_plugin_detail(plugin_type: str, type_name: str):
    """Get detailed information about a specific plugin."""
    try:
        registry, resolved_type_name = _resolve_plugin_registry(plugin_type, type_name)
        if not registry or resolved_type_name not in registry:
            raise HTTPException(status_code=404, detail=f"Plugin not found: {resolved_type_name}")

        manifest = registry.get_manifest(resolved_type_name)
        return {"type_name": resolved_type_name, "manifest": manifest, "is_loaded": True}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Failed to get plugin detail: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))
