from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

_DEFAULT_UVICORN_LOG_LEVEL = "info"
_UVICORN_LOG_LEVEL_ALIASES: dict[str, str] = {
    "warn": "warning",
    "fatal": "critical",
}
_VALID_UVICORN_LOG_LEVELS = frozenset({"critical", "error", "warning", "info", "debug", "trace"})

# Uvicorn's reload default is Path.cwd(). Start-KAIT launches the backend from
# the repository root, which makes watchfiles recursively scan frontend assets,
# runtime data, venvs, and other non-backend trees. On Windows this can crash the
# reloader with WatchfilesRustInternalError: access denied (os error 5). Keep the
# process-level reloader scoped to backend source/plugin directories only.
_UVICORN_RELOAD_SOURCE_DIR_NAMES = (
    "alembic",
    "config",
    "connectors",
    "contracts",
    "core",
    "crud",
    "custom_components",
    "custom_processors",
    "db_models",
    "domains",
    "kait_sdk",
    "middleware",
    "modules",
    "platforms",
    "routers",
    "schemas",
    "services",
    "skills",
    "startup",
    "template_catalog",
    "terminal",
    "tools",
    "triggers",
    "utcp",
    "utils",
)
_WINDOWS_RELOAD_POLL_DELAY_MS = "500"
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "y", "on"})


def _normalize_uvicorn_log_level(raw_level: Any) -> str:
    normalized = str(raw_level or "").strip().lower()
    if not normalized:
        return _DEFAULT_UVICORN_LOG_LEVEL
    normalized = _UVICORN_LOG_LEVEL_ALIASES.get(normalized, normalized)
    if normalized not in _VALID_UVICORN_LOG_LEVELS:
        return _DEFAULT_UVICORN_LOG_LEVEL
    return normalized


def _package_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _resolve_uvicorn_reload_dirs() -> list[str]:
    package_root = _package_root()
    reload_dirs = [
        str((package_root / directory_name).resolve())
        for directory_name in _UVICORN_RELOAD_SOURCE_DIR_NAMES
        if (package_root / directory_name).is_dir()
    ]
    return reload_dirs or [str(package_root.resolve())]


def _configure_watchfiles_environment_for_reload(*, reload: bool) -> None:
    if not reload or sys.platform != "win32":
        return

    # Native Windows recursive watching can still fail with OS-level access
    # errors even when Uvicorn asks watchfiles to ignore permission denial.
    # Polling is slower, but reliable for explicit --reload dev sessions.
    os.environ.setdefault("WATCHFILES_FORCE_POLLING", "true")
    os.environ.setdefault("WATCHFILES_IGNORE_PERMISSION_DENIED", "true")
    os.environ.setdefault("WATCHFILES_POLL_DELAY_MS", _WINDOWS_RELOAD_POLL_DELAY_MS)


def _is_truthy(raw_value: str | None) -> bool:
    return str(raw_value or "").strip().lower() in _TRUTHY_VALUES


def _resolve_uvicorn_reload_enabled(*, requested_reload: bool) -> bool:
    if not requested_reload:
        return False
    if sys.platform != "win32":
        return True
    return _is_truthy(os.getenv("KAIT_ALLOW_WINDOWS_UVICORN_RELOAD"))


def _resolve_uvicorn_worker_count(*, app: str | Any, reload: bool, configured_workers: int) -> int:
    # KAIT server workers are process-level ASGI app replicas, not execution
    # workers. Keep reload/callable/Windows launches single-process because
    # Uvicorn subprocess supervision/socket handoff is not a supported KAIT
    # Windows scaling surface and because duplicated app lifespan side effects
    # (scheduler, trigger, token refresh, plugin watch, process-local state) need
    # explicit leader ownership before server replication is safe.
    if reload or not isinstance(app, str) or sys.platform == "win32":
        return 1
    return max(1, configured_workers)


def _create_bounded_asyncio_loop(*, use_subprocess: bool):
    from uvicorn.loops.asyncio import asyncio_loop_factory

    from kait_os_main.services.runtime import install_bounded_asyncio_executor_shutdown_guard

    loop = asyncio_loop_factory(use_subprocess=use_subprocess)()
    install_bounded_asyncio_executor_shutdown_guard(loop=loop)
    return loop


def bounded_asyncio_loop_factory():
    """Create a single-process Uvicorn loop with loop-scoped bounded teardown."""
    return _create_bounded_asyncio_loop(use_subprocess=False)


def bounded_asyncio_subprocess_loop_factory():
    """Create a supervisor-compatible Uvicorn loop with loop-scoped bounded teardown."""
    return _create_bounded_asyncio_loop(use_subprocess=True)


def run_uvicorn_server(
    *,
    app: str | Any,
    host: str,
    port: int,
    reload: bool,
    log_level: str,
    shutdown_timeout: float,
    install_shutdown_guard: bool = True,
    factory: bool = False,
    server_control=None,
) -> None:
    """Run Uvicorn with the shared KAIT startup policy used by platform entrypoints."""
    from kait_os_main.startup.boot_profile import mark_boot_checkpoint

    effective_reload = _resolve_uvicorn_reload_enabled(requested_reload=reload)
    mark_boot_checkpoint(
        "server_launch.run_uvicorn_server.start",
        {"factory": factory, "reload": effective_reload, "requested_reload": reload},
        once=True,
    )
    import uvicorn

    from kait_os_main.core.config import Config

    normalized_log_level = _normalize_uvicorn_log_level(log_level)
    _configure_watchfiles_environment_for_reload(reload=effective_reload)
    reload_dirs = _resolve_uvicorn_reload_dirs() if effective_reload else None
    # Uvicorn requires an import-string app when subprocess supervision is enabled
    # (`reload` or `workers > 1`). Frozen/platform entrypoints intentionally pass
    # the cached callable app factory directly, so that path must remain single-worker.
    # On Windows, Uvicorn's multiprocess socket handoff is an unsupported KAIT
    # launch mode; keep Windows profile launches single-process and use arq
    # workers for execution concurrency.
    worker_count = _resolve_uvicorn_worker_count(
        app=app,
        reload=effective_reload,
        configured_workers=Config.WORKERS,
    )
    if install_shutdown_guard:
        loop_factory = (
            "kait_os_main.startup.server_launch:bounded_asyncio_subprocess_loop_factory"
            if effective_reload or worker_count > 1
            else "kait_os_main.startup.server_launch:bounded_asyncio_loop_factory"
        )
    else:
        loop_factory = "asyncio"

    mark_boot_checkpoint(
        "server_launch.uvicorn.run.call",
        {
            "workers": worker_count,
            "reload": effective_reload,
            "requested_reload": reload,
            "reload_dirs_count": len(reload_dirs or []),
        },
        once=True,
    )
    options = dict(
        app=app,
        host=host,
        port=port,
        reload=effective_reload,
        reload_dirs=reload_dirs,
        log_level=normalized_log_level,
        lifespan="on",
        workers=worker_count,
        loop=loop_factory,
        ws="wsproto",
        timeout_graceful_shutdown=shutdown_timeout,
        factory=factory,
    )
    if server_control is not None and not effective_reload and worker_count == 1:
        # Keep a concrete Server only for the local single-process control owner.
        # Other profiles, reload and worker supervision retain uvicorn.run.
        server = uvicorn.Server(uvicorn.Config(**options))
        with server_control(server):
            server.run()
        if not server.started:
            raise SystemExit(3)
    else:
        uvicorn.run(**options)
