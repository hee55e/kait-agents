"""
Client Local Entry Point (Wiring)

Goal:
- Client Local MVP를 위해 코드 레벨에서 Profile/Implementations를 명시적으로 주입한다.
- Redis/arq 없이도 /api/execution/* 비동기 실행이 동작하도록 한다.

Run (repo root에서):
  python3 -m platforms.client.main --port 8000

Run (kait_os_main/ 폴더에서):
  python3 -m platforms.client.main --port 8000
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from pathlib import Path

from kait_os_main.contracts.api_routes import LOADING_PATH
from kait_os_main.core.common.env_flags import is_truthy_env_value, is_truthy_env_var
from kait_os_main.core.system.path_provider import is_packaged_runtime
from kait_os_main.platforms.client.control import (
    _clear_engine_state,
    _is_engine_healthy,
    _stop_running_engine,
    _write_engine_state,
    client_shutdown_control,
    handle_client_status_stop_fast_path,
)
from kait_os_main.platforms.path_bootstrap import ensure_project_root_on_path


def _is_local_unrestricted_sandbox_enabled() -> bool:
    # Ensure .env is loaded (core.config handles dotenv loading)
    try:
        import kait_os_main.core.config  # noqa: F401
    except Exception:
        pass
    return is_truthy_env_var("KAIT_LOCAL_UNRESTRICTED_SANDBOX", default="false")


def _ensure_stdio_for_frozen() -> None:
    """
    PyInstaller windowed mode sets sys.stdout/sys.stderr to None.

    Uvicorn's DefaultFormatter calls `sys.stderr.isatty()` when `use_colors` is not provided,
    so we must ensure sys.stderr is a real file-like object before importing/running uvicorn.
    """

    if not is_packaged_runtime():
        return

    log_to_file = is_truthy_env_var("KAIT_LOG_TO_FILE", default="true")

    stream = None
    if log_to_file:
        try:
            log_path = Path(sys.executable).resolve().parent / "KAIT.log"
            stream = log_path.open("a", encoding="utf-8")
        except Exception:
            stream = None

    if stream is None:
        # Last resort: point to devnull to prevent crashes in log formatter init.
        stream = open(os.devnull, "w")

    if sys.stdout is None or log_to_file:
        sys.stdout = stream  # type: ignore[assignment]
    if sys.stderr is None or log_to_file:
        sys.stderr = stream  # type: ignore[assignment]


def _prepare_client_tokenizer(bundle_root: Path, package_root: Path) -> None:
    # The shared entry is also used by Core. Either client resource identifies
    # a full or partially extracted client; do not silently use estimates.
    directory = package_root / "platforms/client/tokenizer"
    if not (bundle_root / "kait_studio/dist").is_dir() and not directory.exists():
        return
    try:
        from kait_os_main.platforms.client.tokenizer_assets import warm_bundled_tokenizer

        warm_bundled_tokenizer(directory)
    except (ImportError, OSError, ValueError, RuntimeError, KeyError) as exc:
        print(
            "CLIENT_TOKENIZER_INVALID: Cannot load the bundled tokenizer. "
            "Repair or reinstall KAIT Client from a verified package.",
            file=sys.stderr, flush=True,
        )
        raise SystemExit(78) from exc


def _ensure_external_plugins_on_path() -> None:
    """
    [Paradigm Shift: Runtime Extensibility]
    Allow loading Python code (Connectors, Processors) from external directories
    even when running as a frozen executable. This decouples 'Engine Updates' from 'Plugin Updates'.
    """
    if not is_packaged_runtime():
        return

    plugin_paths = []

    # 1. Portable: 'plugins' folder next to the executable
    exe_dir = Path(sys.executable).parent
    portable_plugins = exe_dir / "plugins"
    if portable_plugins.exists():
        plugin_paths.append(portable_plugins)

    # 2. User Data: 'KAIT/plugins' in AppData
    try:
        from kait_os_main.services.system.app_paths import get_app_data_root
        user_plugins = get_app_data_root() / "plugins"
        if not user_plugins.exists():
             try:
                user_plugins.mkdir(parents=True, exist_ok=True)
             except Exception:
                pass

        plugin_paths.append(user_plugins)

    except Exception:
        pass

    # Inject into sys.path
    for p in plugin_paths:
        p_str = str(p.resolve())
        if p_str not in sys.path:
            sys.path.insert(0, p_str)




def wire_client_local() -> None:
    ensure_project_root_on_path(current_file=__file__)

    from kait_os_main.core.permissions.capability_profile import (
        resolve_profile_by_name,
        set_active_capability_profile,
    )
    from kait_os_main.platforms.client.implementations.local_filesystem import LocalFileSystem
    from kait_os_main.platforms.client.implementations.local_sandbox import LocalSandbox
    from kait_os_main.platforms.client.implementations.unrestricted_sandbox import UnrestrictedSandbox
    from kait_os_main.services.events.event_bus import set_event_bus_override
    from kait_os_main.services.events.in_memory_event_bus import get_in_memory_event_bus
    from kait_os_main.services.execution.sandbox_factory import set_sandbox_provider_override
    from kait_os_main.services.system.filesystem_factory import set_filesystem_provider_override

    set_active_capability_profile(resolve_profile_by_name("client_local"))
    set_event_bus_override(get_in_memory_event_bus())
    def _select_local_sandbox(config):
        if _is_local_unrestricted_sandbox_enabled():
            return UnrestrictedSandbox(config)
        return LocalSandbox(config)

    set_sandbox_provider_override(_select_local_sandbox)
    set_filesystem_provider_override(lambda ctx=None: LocalFileSystem(context=ctx))


def main(argv: list[str] | None = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="KAIT Client Local (Single Process) server")
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "17801")))
    parser.add_argument("--reload", action="store_true", default=is_truthy_env_var("RELOAD", default="false"))
    parser.add_argument("--log-level", default=os.getenv("LOG_LEVEL", "info"))
    parser.add_argument(
        "--open-ui",
        dest="open_ui",
        action="store_true",
        default=None,
        help="Open the UI automatically in a browser after the server starts (overrides KAIT_AUTO_OPEN_UI).",
    )
    parser.add_argument(
        "--no-open-ui",
        dest="open_ui",
        action="store_false",
        default=None,
        help="Do not open the UI automatically (overrides KAIT_AUTO_OPEN_UI).",
    )
    parser.add_argument("--status", action="store_true", help="Print running status and exit.")
    parser.add_argument("--stop", action="store_true", help="Stop a running engine and exit.")
    parser.add_argument("--restart", action="store_true", help="Restart the engine if already running.")
    parser.add_argument("--allow-multi", action="store_true", help="Allow multiple instances (unsafe).")
    parser.add_argument("--version", action="store_true", help="Print packaged engine version/build label and exit.")
    parser.add_argument("--build-info", action="store_true", help="Print packaged engine build identity JSON and exit.")
    parser.add_argument("--desktop-owner-login-pipe", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(raw_argv)

    if args.desktop_owner_login_pipe:
        if (not is_packaged_runtime() or args.host != "127.0.0.1" or args.reload or args.restart
                or args.allow_multi or args.stop or args.status or args.version or args.build_info):
            parser.error("Protected Desktop login requires a fresh bundled loopback Engine")
        from kait_os_main.services.browser.login_desktop_pipe import install_inherited_desktop_login_pipe

        install_inherited_desktop_login_pipe()

    if args.version:
        from kait_os_main.platforms.client.build_identity import get_version_label

        print(get_version_label(), flush=True)
        return

    if args.build_info:
        from kait_os_main.platforms.client.build_identity import format_build_identity_json

        print(format_build_identity_json(), flush=True)
        return

    if handle_client_status_stop_fast_path(raw_argv):
        return

    # Safety guard: avoid port 8000 unless explicitly allowed.
    if args.port == 8000 and not is_truthy_env_var("KAIT_ALLOW_PORT_8000", default="false"):
        args.port = 17801
        os.environ["PORT"] = str(args.port)

    ensure_project_root_on_path(current_file=__file__)

    # Early duplicate-engine handling. Status/stop are owned by client.control fast path.
    already_running = _is_engine_healthy(args.host, args.port)
    if already_running and not args.allow_multi:
        if args.restart:
            if not _stop_running_engine(args.host, args.port):
                print("Failed to stop KAIT Engine; restart aborted.", flush=True)
                raise SystemExit(1)
        else:
            # Respect open UI policy only when explicitly requested
            if args.open_ui is True:
                try:
                    import webbrowser

                    webbrowser.open(f"http://{args.host}:{args.port}{LOADING_PATH}")
                except Exception:
                    pass
            print("KAIT Engine already running. Exiting to prevent duplicate launch.", flush=True)
            return

    if is_packaged_runtime():
        from kait_os_main.core.system.path_provider import get_bundle_root, get_package_root

        os.environ.setdefault("KAIT_LOG_TO_FILE", "true")
        _ensure_stdio_for_frozen()
        _prepare_client_tokenizer(get_bundle_root(), get_package_root())

    # Persist a stable master key for encrypting user secrets (User Settings > Env).
    # Without this, encrypted secrets cannot be decrypted after restart.
    if not os.getenv("KAIT_MASTER_KEY"):
        try:
            from cryptography.fernet import Fernet

            from kait_os_main.services.system.app_paths import get_app_data_root

            master_file = get_app_data_root() / "master.key"
            master_file.parent.mkdir(parents=True, exist_ok=True)
            if master_file.exists():
                master = master_file.read_text(encoding="utf-8").strip()
            else:
                master = Fernet.generate_key().decode("ascii")
                master_file.write_text(master, encoding="utf-8")
            if master:
                os.environ["KAIT_MASTER_KEY"] = master
        except Exception:
            pass

    # Packaged executable defaults (no env config required)
    if is_packaged_runtime():
        os.environ.setdefault("ENVIRONMENT", "production")
        os.environ.setdefault("USE_LAZY_LOADING", "true")
        # Default to not opening an external browser for packaged engine builds.
        # Desktop shells (Electron tray) are responsible for hosting the UI.
        os.environ.setdefault("KAIT_AUTO_OPEN_UI", "auto")
        os.environ.setdefault("INCLUDE_STARTUP_STATUS_IN_HEALTH", "true")
        # Align auth token expiry with existing expectations (client-local should not force re-login every 30 minutes).
        os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "10080")  # 7 days

        # Persist a stable SECRET_KEY for JWT across restarts (do not rely on .env/CWD).
        if not os.getenv("SECRET_KEY"):
            from kait_os_main.services.system.app_paths import get_app_data_root

            secret_file = get_app_data_root() / "secret.key"
            try:
                secret_file.parent.mkdir(parents=True, exist_ok=True)
                if secret_file.exists():
                    secret = secret_file.read_text(encoding="utf-8").strip()
                else:
                    secret = secrets.token_urlsafe(64)
                    secret_file.write_text(secret, encoding="utf-8")
                if secret:
                    os.environ["SECRET_KEY"] = secret
            except Exception:
                # Fall back to process-only default (tokens won't survive restarts if this fails).
                pass

        if not os.getenv("DATABASE_URL"):
            from kait_os_main.services.system.app_paths import get_app_data_root

            db_path = get_app_data_root() / "db" / "kait.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"

        # Force DB runtime globals to the packaged client-local SQLite contract
        # before broader app imports can observe stale module-level configuration.
        from kait_os_main.db_models.database import reconfigure_database_runtime

        reconfigure_database_runtime(os.environ.get("DATABASE_URL"))

    # Source-mode client_local: a fresh clone has no .env, PostgreSQL or Redis.
    # Match the packaged/launcher SQLite contract only when no database is configured at all,
    # so an explicit DATABASE_URL or DB_HOST/DB_NAME (.env) still selects that database.
    if not is_packaged_runtime() and not (
        os.getenv("DATABASE_URL") or os.getenv("DB_HOST") or os.getenv("DB_NAME")
    ):
        from kait_os_main.services.system.app_paths import get_app_data_root

        db_path = get_app_data_root() / "db" / "kait.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
        from kait_os_main.db_models.database import reconfigure_database_runtime

        reconfigure_database_runtime(os.environ["DATABASE_URL"])

    # [Paradigm Shift] Enable external connectors/plugins
    _ensure_external_plugins_on_path()

    # This entrypoint is the single API owner, even without the managed launcher.
    # Viewport routing consumes the process role and Config endpoint; CLI overrides
    # must agree with the socket we actually bind. Do not relax routing in workers.
    os.environ.setdefault("KAIT_PROCESS_NAME", "backend")
    os.environ["HOST"] = args.host
    os.environ["PORT"] = str(args.port)
    from kait_os_main.core.config import Config

    Config.HOST = args.host
    Config.PORT = args.port

    wire_client_local()
    if args.desktop_owner_login_pipe:
        from kait_os_main.core.execution.backend_resolver import is_arq_backend
        from kait_os_main.services.browser.login_challenge import install_bundled_local_login_challenges

        # An explicitly configured external worker still needs the shared Redis fence.
        if not is_arq_backend():
            install_bundled_local_login_challenges()
    from kait_os_main.services.runtime import resolve_server_graceful_shutdown_timeout
    from kait_os_main.startup.server_launch import run_uvicorn_server

    shutdown_timeout = resolve_server_graceful_shutdown_timeout(args.reload)

    if is_packaged_runtime():
        try:
            import datetime

            now = datetime.datetime.now().isoformat(timespec="seconds")
            print(f"\n[{now}] KAIT starting (host={args.host}, port={args.port})", flush=True)
        except Exception:
            pass

    # Auto-open UI (external browser). Prefer explicit CLI flags, otherwise env var.
    should_open_ui = args.open_ui
    if should_open_ui is None:
        raw = os.getenv("KAIT_AUTO_OPEN_UI", "false").strip().lower()
        if raw == "auto":
            should_open_ui = True
        else:
            should_open_ui = is_truthy_env_value(raw, default="false")

    if is_packaged_runtime() and should_open_ui:
        import socket
        import threading
        import webbrowser

        url = f"http://{args.host}:{args.port}{LOADING_PATH}"

        def _open_when_ready() -> None:
            deadline = time.time() + 30.0
            while time.time() < deadline:
                try:
                    with socket.create_connection((args.host, args.port), timeout=0.5):
                        webbrowser.open(url)
                        return
                except Exception:
                    time.sleep(0.2)

            # Even if readiness check failed, attempt once (user will see error page if server didn't start).
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open_when_ready, daemon=True).start()

    # Persist engine state (pid/port) for stop/restart
    _write_engine_state(args.host, args.port)

    if is_packaged_runtime():
        from kait_os_main.app import get_app as app_factory

        try:
            run_uvicorn_server(
                app=app_factory,
                host=args.host,
                port=args.port,
                reload=False,
                log_level=args.log_level,
                shutdown_timeout=shutdown_timeout,
                factory=True,
                server_control=client_shutdown_control,
            )
        finally:
            _clear_engine_state(expected_pid=os.getpid())
    else:
        try:
            run_uvicorn_server(
                app="kait_os_main.app:get_app",
                host=args.host,
                port=args.port,
                reload=args.reload,
                log_level=args.log_level,
                shutdown_timeout=shutdown_timeout,
                factory=True,
                server_control=client_shutdown_control,
            )
        finally:
            _clear_engine_state(expected_pid=os.getpid())


if __name__ == "__main__":
    main()
