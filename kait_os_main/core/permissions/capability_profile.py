"""
Runtime Capability Profile

의도:
- 환경(Cloud/Client)을 코드 곳곳에서 if로 판별하지 않고,
  런타임에서 선택된 프로필 하나로 권한/정책의 기준을 고정한다.
- Tool Registry(노출) + Tool Executor(실행)에 동일 프로필을 적용할 수 있게 한다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from kait_os_main.core.common.env_flags import is_truthy_env_value

PROFILE_CLIENT_LOCAL = "client_local"
PROFILE_SERVER = "server"
PROFILE_CLOUD_STRICT = "cloud_strict"
PROFILE_CLOUD_ALIAS = "cloud"

# Host process / PTY execution surfaces reserved out of the strict cloud profile.
# Shared by registry load-skip, runtime policy, and direct HTTP admission.
CLOUD_STRICT_HOST_TOOL_NAMES = frozenset(
    {
        "bash",
        "shell",
        "terminal",
        "run_command",
        "run_and_wait",
        "command_status",
        "send_command_input",
        "read_terminal",
        "exec_command",
        "write_stdin",
        "session_status",
    }
)

# Unified CLI choices (run.py compatibility keeps "cloud" alias).
RUN_PROFILE_CHOICES: tuple[str, ...] = (
    PROFILE_CLIENT_LOCAL,
    PROFILE_SERVER,
    PROFILE_CLOUD_STRICT,
    PROFILE_CLOUD_ALIAS,
)

# Cloud entrypoint only needs server/strict (+ cloud alias for backward compatibility).
CLOUD_PROFILE_CHOICES: tuple[str, ...] = (
    PROFILE_SERVER,
    PROFILE_CLOUD_STRICT,
    PROFILE_CLOUD_ALIAS,
)


@dataclass(frozen=True)
class CapabilityProfile:
    name: str

    allow_network: bool
    allow_filesystem: bool
    allow_self_modify: bool
    allow_embedded_code_tools: bool

    hide_denied_tools: bool

    category_denylist: frozenset[str] = frozenset()
    tool_denylist: frozenset[str] = frozenset()
    category_load_skiplist: frozenset[str] = frozenset()
    tool_load_skiplist: frozenset[str] = frozenset()
    # Experimental run-wide restrictions are a deployment policy, never a tool
    # argument or a run-cache flag. Unknown/custom profiles stay conservative.
    restrict_observed_effects: bool = True


_ACTIVE_PROFILE_OVERRIDE: CapabilityProfile | None = None

# Profile env precedence for entrypoint/runtime compatibility.
RUN_PROFILE_ENV_KEYS = ("KAIT_RUN_PROFILE", "KAIT_RUNTIME_PROFILE")
CLOUD_PROFILE_ENV_KEYS = ("KAIT_CLOUD_PROFILE", "KAIT_RUNTIME_PROFILE")


def normalize_profile_name(profile_name: str | None, *, default: str = PROFILE_SERVER) -> str:
    """Normalize profile name and preserve historical aliases."""
    normalized = (profile_name or default).strip().lower()
    if normalized in {PROFILE_CLOUD_ALIAS, PROFILE_SERVER}:
        return PROFILE_SERVER
    if normalized in {PROFILE_CLIENT_LOCAL, PROFILE_CLOUD_STRICT}:
        return normalized
    return default


def resolve_profile_env(
    *,
    env_names: tuple[str, ...] = RUN_PROFILE_ENV_KEYS,
    default: str | None = None,
) -> str | None:
    """Resolve profile from env keys in priority order."""
    for env_name in env_names:
        raw = os.getenv(env_name)
        if raw:
            return raw
    return default


def resolve_profile_name_from_env(
    *,
    default: str,
    env_names: tuple[str, ...] = RUN_PROFILE_ENV_KEYS,
) -> str:
    """Normalize and resolve profile name from env precedence."""
    return normalize_profile_name(resolve_profile_env(env_names=env_names), default=default)


def set_active_capability_profile(profile: CapabilityProfile) -> None:
    """
    Override the active profile (code-level wiring).

    Used by entrypoints like `platforms/client/main.py` to avoid env-based implicit branching.
    """
    global _ACTIVE_PROFILE_OVERRIDE
    _ACTIVE_PROFILE_OVERRIDE = profile


def clear_active_capability_profile_override() -> None:
    global _ACTIVE_PROFILE_OVERRIDE
    _ACTIVE_PROFILE_OVERRIDE = None


def resolve_profile_by_name(profile_name: str) -> CapabilityProfile:
    profile_name = normalize_profile_name(profile_name, default=PROFILE_SERVER)

    if profile_name == PROFILE_CLOUD_STRICT:
        return CapabilityProfile(
            name=PROFILE_CLOUD_STRICT,
            allow_network=True,
            allow_filesystem=False,
            allow_self_modify=False,
            allow_embedded_code_tools=False,
            hide_denied_tools=True,
            category_denylist=frozenset(
                {
                    "filesystem",
                    "self_modify",
                    "code",
                    "meta",
                    "ai_builder",
                }
            ),
            tool_denylist=frozenset({"http_request", *CLOUD_STRICT_HOST_TOOL_NAMES}),
            # Cloud strict: native/host-sensitive tools are not even indexed/loaded into registries.
            category_load_skiplist=frozenset({"filesystem", "self_modify"}),
            tool_load_skiplist=CLOUD_STRICT_HOST_TOOL_NAMES,
        )

    if profile_name == PROFILE_CLIENT_LOCAL:
        return CapabilityProfile(
            name=PROFILE_CLIENT_LOCAL,
            restrict_observed_effects=False,
            allow_network=True,
            allow_filesystem=True,
            allow_self_modify=True,
            allow_embedded_code_tools=True,
            hide_denied_tools=False,
        )

    return CapabilityProfile(
        name=PROFILE_SERVER,
        restrict_observed_effects=False,
        allow_network=True,
        allow_filesystem=True,
        allow_self_modify=True,
        allow_embedded_code_tools=True,
        hide_denied_tools=False,
    )


def get_active_capability_profile() -> CapabilityProfile:
    """
    Active profile resolver (env-driven).

    Env:
      - KAIT_RUN_PROFILE: server | cloud_strict | client_local
      - KAIT_RUNTIME_PROFILE: server | cloud_strict | client_local
      - KAIT_HIDE_DENIED_TOOLS: (optional) override hide_denied_tools
    """
    if _ACTIVE_PROFILE_OVERRIDE is not None:
        base = _ACTIVE_PROFILE_OVERRIDE
    else:
        raw_profile = resolve_profile_env(env_names=RUN_PROFILE_ENV_KEYS, default=PROFILE_SERVER)
        base = resolve_profile_by_name(raw_profile)

    # Optional override
    hide_override = os.getenv("KAIT_HIDE_DENIED_TOOLS")
    if hide_override is not None:
        return CapabilityProfile(
            **{
                **base.__dict__,
                "hide_denied_tools": is_truthy_env_value(hide_override, default=str(base.hide_denied_tools).lower()),
            }
        )

    return base
