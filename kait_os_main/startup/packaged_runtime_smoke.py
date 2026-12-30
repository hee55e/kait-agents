from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from kait_os_main.contracts.api_routes import (
    API_BUILD_INFO_PATH,
    API_VERSION_PATH,
    BUILD_INFO_PATH,
    CONVERSATION_API_PREFIX,
    CONVERSATION_SESSIONS_TEST_PATH,
    EPHEMERAL_API_PREFIX,
    HEALTH_PATH,
    ROOT_PATH,
    VERSION_PATH,
)
from kait_os_main.utils.datetime_utils import get_utc_now


PACKAGED_DEEP_SMOKE_ENV = "KAIT_ENABLE_PACKAGED_DEEP_SMOKE"
_REQUIRED_CONTEXT_OUTPUTS = ("system_prompt_parts", "history_parts", "user_prompt_parts")
_REQUIRED_HANDLER_PROVIDER_TYPES = ("http", "https", "native")


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def is_packaged_deep_smoke_enabled() -> bool:
    """Return whether the read-only packaged deep smoke endpoint is exposed."""
    return _truthy(os.getenv(PACKAGED_DEEP_SMOKE_ENV))


def _compact_list(values: list[str] | set[str] | tuple[str, ...], *, limit: int = 30) -> list[str]:
    return sorted(str(value) for value in values if str(value))[:limit]


def _check_payload(ok: bool, summary: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": bool(ok),
        "status": "passed" if ok else "failed",
        "summary": summary,
        "details": details or {},
    }


def _run_check(name: str, fn) -> dict[str, Any]:
    try:
        result = fn()
    except Exception as exc:  # pragma: no cover - defensive diagnostic surface
        return _check_payload(
            False,
            f"{name} check raised {type(exc).__name__}: {exc}",
            {"error_type": type(exc).__name__},
        )
    if isinstance(result, dict) and "ok" in result:
        return result
    return _check_payload(False, f"{name} returned an invalid diagnostic payload")


def _check_context_filter_registry() -> dict[str, Any]:
    from kait_os_main.core.context.filters.registry import FilterRegistry

    registry = FilterRegistry.get_instance()
    filter_types = sorted(registry.list_types())
    output_types = sorted(registry.get_all_output_types())
    missing_outputs = [output for output in _REQUIRED_CONTEXT_OUTPUTS if output not in output_types]
    ok = bool(filter_types) and not missing_outputs
    return _check_payload(
        ok,
        f"Loaded {len(filter_types)} context filter(s) across {len(output_types)} output type(s).",
        {
            "filter_count": len(filter_types),
            "output_types": output_types,
            "missing_required_output_types": missing_outputs,
            "filter_examples": _compact_list(filter_types),
        },
    )


def _check_tool_handler_registry() -> dict[str, Any]:
    from kait_os_main.tools.handlers.registry import HandlerRegistry

    registry = HandlerRegistry.get_instance()
    handler_types = sorted(registry.list_types())
    provider_types = sorted(registry.list_provider_types())
    missing_provider_types = [provider for provider in _REQUIRED_HANDLER_PROVIDER_TYPES if provider not in provider_types]
    ok = bool(handler_types) and bool(provider_types) and not missing_provider_types
    return _check_payload(
        ok,
        f"Loaded {len(handler_types)} handler(s) with {len(provider_types)} provider type mapping(s).",
        {
            "handler_count": len(handler_types),
            "provider_type_count": len(provider_types),
            "missing_required_provider_types": missing_provider_types,
            "handler_examples": _compact_list(handler_types),
            "provider_type_examples": _compact_list(provider_types),
        },
    )


def _check_utcp_manual_registry() -> dict[str, Any]:
    from kait_os_main.routers.tools.utcp_tools import UTCP_BASE_PATH, load_all_tools

    tools = load_all_tools()
    names = sorted({str(tool.get("name") or "") for tool in tools if isinstance(tool, dict) and tool.get("name")})
    provider_types = sorted(
        {
            str((tool.get("tool_provider") or {}).get("provider_type") or "")
            for tool in tools
            if isinstance(tool, dict) and isinstance(tool.get("tool_provider"), dict)
        }
        - {""}
    )
    ok = Path(UTCP_BASE_PATH).exists() and bool(names)
    return _check_payload(
        ok,
        f"Loaded {len(names)} UTCP/direct tool manual(s).",
        {
            "utcp_base_path": str(UTCP_BASE_PATH),
            "utcp_base_exists": Path(UTCP_BASE_PATH).exists(),
            "tool_count": len(names),
            "provider_types": provider_types[:50],
            "tool_examples": names[:30],
        },
    )


def _check_connector_catalog() -> dict[str, Any]:
    from kait_os_main.services.system.app_paths import get_package_root

    manifest_path = get_package_root() / "connectors" / "manifest.json"
    catalog: dict[str, Any] = {}
    if manifest_path.exists():
        catalog = json.loads(manifest_path.read_text(encoding="utf-8"))
    connector_names = sorted(name for name in catalog if isinstance(name, str)) if isinstance(catalog, dict) else []
    ready_count = sum(1 for value in catalog.values() if isinstance(value, dict) and value.get("is_ready")) if isinstance(catalog, dict) else 0
    ok = manifest_path.exists() and bool(connector_names)
    return _check_payload(
        ok,
        f"Loaded connector catalog with {len(connector_names)} connector(s), {ready_count} marked ready.",
        {
            "manifest_path": str(manifest_path),
            "manifest_exists": manifest_path.exists(),
            "connector_count": len(connector_names),
            "ready_count": ready_count,
            "connector_examples": connector_names[:30],
        },
    )


def _sqlite_path_from_url(database_url: str) -> str:
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            return database_url[len(prefix) :]
    return ""


def _check_sqlite_local_storage() -> dict[str, Any]:
    from kait_os_main.db_models import database as database_module
    from kait_os_main.services.system.app_paths import get_app_data_root, get_user_storage_root

    database_url = os.getenv("DATABASE_URL") or str(getattr(database_module, "DATABASE_URL", ""))
    is_sqlite = database_url.strip().lower().startswith("sqlite")
    db_path_text = _sqlite_path_from_url(database_url)
    db_parent_exists = False
    db_parent = ""
    if db_path_text and db_path_text != ":memory:":
        db_parent = str(Path(db_path_text).expanduser().parent)
        db_parent_exists = Path(db_parent).exists()
    elif db_path_text == ":memory:":
        db_parent_exists = True

    app_data_root = get_app_data_root()
    user_storage_root = get_user_storage_root()
    ok = is_sqlite and db_parent_exists and app_data_root.exists()
    return _check_payload(
        ok,
        "SQLite/local storage contract is initialized." if ok else "SQLite/local storage contract is not fully initialized.",
        {
            "database_url_scheme": database_url.split(":", 1)[0] if database_url else "",
            "is_sqlite": is_sqlite,
            "db_path": db_path_text,
            "db_parent": db_parent,
            "db_parent_exists": db_parent_exists,
            "app_data_root": str(app_data_root),
            "app_data_root_exists": app_data_root.exists(),
            "user_storage_root": str(user_storage_root),
        },
    )


def _route_paths(app: Any | None) -> set[str]:
    if app is None:
        return set()
    paths: set[str] = set()
    for route in getattr(app, "routes", []) or []:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.add(path)
    return paths


def _check_ephemeral_minimal_conversation_routes(app: Any | None) -> dict[str, Any]:
    paths = _route_paths(app)
    required_minimal = {HEALTH_PATH, VERSION_PATH, BUILD_INFO_PATH, ROOT_PATH}
    missing_minimal = sorted(required_minimal - paths)
    conversation_present = any(path.startswith(CONVERSATION_API_PREFIX) for path in paths) or CONVERSATION_SESSIONS_TEST_PATH in paths
    ephemeral_present = any(path.startswith(EPHEMERAL_API_PREFIX) for path in paths) or CONVERSATION_SESSIONS_TEST_PATH in paths
    ok = not missing_minimal and conversation_present and ephemeral_present
    return _check_payload(
        ok,
        "Minimal conversation/ephemeral route surface is registered." if ok else "Minimal conversation/ephemeral route surface is incomplete.",
        {
            "route_count": len(paths),
            "missing_minimal_routes": missing_minimal,
            "conversation_route_present": conversation_present,
            "ephemeral_or_minimal_route_present": ephemeral_present,
            "matched_conversation_routes": sorted(path for path in paths if path.startswith(CONVERSATION_API_PREFIX))[:20],
            "matched_ephemeral_routes": sorted(path for path in paths if path.startswith(EPHEMERAL_API_PREFIX))[:20],
        },
    )


def _check_studio_api_connectivity(app: Any | None) -> dict[str, Any]:
    from kait_os_main.startup.runtime_contracts import resolve_frontend_build_dir

    paths = _route_paths(app)
    frontend_build_dir = resolve_frontend_build_dir(require_index_html=True)
    required_api_routes = {ROOT_PATH, HEALTH_PATH, API_VERSION_PATH, API_BUILD_INFO_PATH, VERSION_PATH, BUILD_INFO_PATH}
    missing_api_routes = sorted(required_api_routes - paths)
    ok = not missing_api_routes
    return _check_payload(
        ok,
        "Studio root and basic API routes are registered." if ok else "Studio/API basic route registration is incomplete.",
        {
            "frontend_build_dir": str(frontend_build_dir) if frontend_build_dir else "",
            "frontend_build_available": frontend_build_dir is not None,
            "missing_api_routes": missing_api_routes,
            "registered_api_routes": sorted(path for path in paths if path in required_api_routes),
        },
    )


def collect_packaged_runtime_deep_smoke(app: Any | None = None) -> dict[str, Any]:
    """Collect read-only packaged runtime readiness diagnostics.

    This is intentionally scoped to checks that prove packaged demo runtime
    readiness beyond `/health` without executing user tools or mutating user data.
    """
    checks = {
        "context_filter_registry": _run_check("context_filter_registry", _check_context_filter_registry),
        "tool_handler_registry": _run_check("tool_handler_registry", _check_tool_handler_registry),
        "utcp_manual_registry": _run_check("utcp_manual_registry", _check_utcp_manual_registry),
        "connector_catalog": _run_check("connector_catalog", _check_connector_catalog),
        "sqlite_local_storage": _run_check("sqlite_local_storage", _check_sqlite_local_storage),
        "ephemeral_minimal_conversation_route": _run_check(
            "ephemeral_minimal_conversation_route",
            lambda: _check_ephemeral_minimal_conversation_routes(app),
        ),
        "studio_basic_api_connectivity": _run_check(
            "studio_basic_api_connectivity",
            lambda: _check_studio_api_connectivity(app),
        ),
    }
    failed = [name for name, payload in checks.items() if not bool(payload.get("ok"))]
    return {
        "schema_version": "1.0.0",
        "status": "healthy" if not failed else "degraded",
        "ok": not failed,
        "timestamp": get_utc_now().isoformat(),
        "enabled_env": PACKAGED_DEEP_SMOKE_ENV,
        "summary": {
            "total_checks": len(checks),
            "passed_count": len(checks) - len(failed),
            "failed_count": len(failed),
            "failed_checks": failed,
        },
        "checks": checks,
    }
