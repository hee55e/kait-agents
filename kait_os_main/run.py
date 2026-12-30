"""
Unified entrypoint for KAIT runtime.

Profiles:
  - client_local: local single-process dev runtime
  - server: default server profile (cloud wiring without strict sandbox)
  - cloud_strict: strict sandbox profile for server

Usage:
  python -m kait_os_main.run --profile client_local --port 17801
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

def _resolve_profile_default(default_profile: str) -> str:
    """Resolve base profile from environment."""
    from kait_os_main.core.permissions.capability_profile import resolve_profile_name_from_env

    return resolve_profile_name_from_env(default=default_profile)


def _normalize_profile(value: str, *, default: str) -> str:
    from kait_os_main.core.permissions.capability_profile import normalize_profile_name

    return normalize_profile_name(value, default=default)


def _load_profile_contracts() -> tuple[str, str, str, tuple[str, ...] | list[str]]:
    from kait_os_main.core.permissions.capability_profile import (
        PROFILE_CLIENT_LOCAL,
        PROFILE_CLOUD_STRICT,
        PROFILE_SERVER,
        RUN_PROFILE_CHOICES,
    )

    return PROFILE_CLIENT_LOCAL, PROFILE_CLOUD_STRICT, PROFILE_SERVER, RUN_PROFILE_CHOICES


def _handle_fast_path(argv: Sequence[str]) -> bool:
    if len(argv) == 1 and argv[0] in {"--version", "-v"}:
        from kait_os_main.startup.boot_profile import mark_boot_checkpoint
        from kait_os_main.startup.runtime_contracts import APP_VERSION_LABEL

        mark_boot_checkpoint("run.fast_path.version", once=True)
        print(APP_VERSION_LABEL)
        return True
    return False


def main(
    argv: Sequence[str] | None = None,
    *,
    default_profile: str = "client_local",
) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    from kait_os_main.startup.boot_profile import mark_boot_checkpoint

    mark_boot_checkpoint("run.main.entry", {"argv_count": len(raw_argv)}, once=True)
    if _handle_fast_path(raw_argv):
        return

    from kait_os_main.config.bootstrap import load_env

    load_env()
    mark_boot_checkpoint("run.env.loaded", once=True)

    PROFILE_CLIENT_LOCAL, PROFILE_CLOUD_STRICT, PROFILE_SERVER, RUN_PROFILE_CHOICES = _load_profile_contracts()
    parser = argparse.ArgumentParser(add_help=True, description="KAIT unified entrypoint")
    parser.add_argument(
        "--profile",
        default=_resolve_profile_default(default_profile=default_profile),
        choices=RUN_PROFILE_CHOICES,
        help="Execution profile (client_local | server | cloud_strict)",
    )
    args, rest = parser.parse_known_args(raw_argv)

    profile = _normalize_profile(args.profile, default=default_profile)
    mark_boot_checkpoint("run.profile.resolved", {"profile": profile}, once=True)

    if profile == PROFILE_CLIENT_LOCAL:
        mark_boot_checkpoint("run.platform.dispatch_client", once=True)
        from kait_os_main.platforms.client.control import handle_client_status_stop_fast_path

        if handle_client_status_stop_fast_path(list(rest)):
            return

        from kait_os_main.platforms.client.main import main as run_client

        run_client(list(rest))
        return

    mark_boot_checkpoint("run.platform.dispatch_cloud", {"profile": profile}, once=True)
    from kait_os_main.platforms.cloud.main import main as run_server

    # Keep a single cloud entrypoint and pass the resolved profile explicitly.
    cloud_profile = PROFILE_CLOUD_STRICT if profile == PROFILE_CLOUD_STRICT else PROFILE_SERVER
    run_server(["--profile", cloud_profile, *list(rest)])


if __name__ == "__main__":
    main()
