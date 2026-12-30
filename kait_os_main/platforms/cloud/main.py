"""
Cloud Entry Point (Wiring)

Goal:
- Cloud(서버) 실행을 위한 wiring을 코드 레벨로 명시화한다.
- direct cloud entrypoint의 기본은 fail-closed `cloud_strict`다.
- self-host 호환이 필요하면 `--profile server` 또는 명시적 runtime profile env를 사용한다.

Run (repo root에서):
  python3 -m platforms.cloud.main --port 8000
  python3 -m platforms.cloud.main --profile server --port 8000  # explicit self-host opt-in
"""

from __future__ import annotations

import argparse
import os
import sys

from kait_os_main.core.permissions.capability_profile import (
    CLOUD_PROFILE_CHOICES,
    CLOUD_PROFILE_ENV_KEYS,
    PROFILE_CLOUD_STRICT,
    PROFILE_SERVER,
    normalize_profile_name,
    resolve_profile_by_name,
    set_active_capability_profile,
    resolve_profile_name_from_env,
)
from kait_os_main.platforms.path_bootstrap import ensure_project_root_on_path
from kait_os_main.core.common.env_flags import is_truthy_env_var


def resolve_cloud_profile_name(
    *,
    profile_name: str | None = None,
    strict: bool = False,
) -> str:
    """Resolve cloud entrypoint profile with a fail-closed strict default."""
    if strict:
        return PROFILE_CLOUD_STRICT
    return normalize_profile_name(profile_name, default=PROFILE_CLOUD_STRICT)


def resolve_cloud_cli_default_profile() -> str:
    """Resolve explicit environment override or the strict cloud default."""
    return resolve_profile_name_from_env(
        default=PROFILE_CLOUD_STRICT,
        env_names=CLOUD_PROFILE_ENV_KEYS,
    )


def wire_cloud(
    *,
    profile_name: str | None = None,
    strict: bool = False,
) -> None:
    ensure_project_root_on_path(current_file=__file__)
    from kait_os_main.platforms.cloud.implementations.docker_sandbox import DockerSandbox
    from kait_os_main.services.events.event_bus import clear_event_bus_override
    from kait_os_main.services.execution.sandbox_factory import (
        clear_sandbox_provider_override,
        set_sandbox_provider_override,
    )
    from kait_os_main.services.system.filesystem_factory import (
        clear_filesystem_provider_override,
        set_filesystem_provider_override,
    )

    normalized_profile = resolve_cloud_profile_name(
        profile_name=profile_name,
        strict=strict,
    )
    set_active_capability_profile(resolve_profile_by_name(normalized_profile))

    # Default(EventChannel) 사용
    clear_event_bus_override()
    clear_filesystem_provider_override()
    clear_sandbox_provider_override()

    if normalized_profile == PROFILE_CLOUD_STRICT:
        set_sandbox_provider_override(lambda _config: DockerSandbox())
        from kait_os_main.platforms.cloud.implementations.restricted_filesystem import RestrictedFileSystem

        set_filesystem_provider_override(lambda _ctx=None: RestrictedFileSystem())


def main(argv: list[str] | None = None) -> None:
    default_profile = resolve_cloud_cli_default_profile()

    parser = argparse.ArgumentParser(description="KAIT Cloud server")
    parser.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    parser.add_argument("--reload", action="store_true", default=is_truthy_env_var("RELOAD", default="false"))
    parser.add_argument("--log-level", default=os.getenv("LOG_LEVEL", "info"))
    parser.add_argument(
        "--profile",
        default=default_profile,
        choices=CLOUD_PROFILE_CHOICES,
        help="Cloud runtime profile (default: cloud_strict; server is explicit self-host opt-in)",
    )
    parser.add_argument("--strict", action="store_true", help="Deprecated alias for --profile cloud_strict")
    args = parser.parse_args(argv)

    ensure_project_root_on_path(current_file=__file__)

    from kait_os_main.services.runtime import resolve_server_graceful_shutdown_timeout
    from kait_os_main.startup.server_launch import run_uvicorn_server

    selected_profile = PROFILE_CLOUD_STRICT if args.strict else args.profile
    wire_cloud(profile_name=selected_profile)
    shutdown_timeout = resolve_server_graceful_shutdown_timeout(args.reload)
    control = None
    if os.getenv("KAIT_NATIVE_LAUNCH_CONTROL") == "file-v1":
        if args.reload:
            raise RuntimeError("Native owned server control rejects reload")
        from kait_os_main.platforms.client.control import _write_engine_state, client_shutdown_control
        _write_engine_state(args.host, args.port)
        control = client_shutdown_control

    if getattr(sys, "frozen", False):
        from app import get_app as app_factory

        run_uvicorn_server(
            app=app_factory,
            host=args.host,
            port=args.port,
            reload=False,
            log_level=args.log_level,
            shutdown_timeout=shutdown_timeout,
            factory=True,
            server_control=control,
        )
    else:
        run_uvicorn_server(
            app="kait_os_main.app:get_app",
            host=args.host,
            port=args.port,
            reload=args.reload,
            log_level=args.log_level,
            shutdown_timeout=shutdown_timeout,
            factory=True,
            server_control=control,
        )


if __name__ == "__main__":
    main()
