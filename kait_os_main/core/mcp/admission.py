"""Fail-closed admission for MCP stdio host-process execution."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from kait_os_main.core.permissions.capability_profile import (
    PROFILE_CLIENT_LOCAL,
    PROFILE_SERVER,
    get_active_capability_profile,
)

_INTERNAL_OWNER_WINDOWS_COMPUTER_USE = "windows_computer_use"


@dataclass(frozen=True, slots=True)
class _InternalStdioAdmission:
    owner: str
    server_name: str
    server_config_fingerprint: str


_INTERNAL_STDIO_ADMISSION: ContextVar[_InternalStdioAdmission | None] = ContextVar(
    "kait_internal_mcp_stdio_admission",
    default=None,
)


class MCPAdmissionError(ValueError):
    """MCP admission failure with a stable machine-readable code."""

    error_code = "mcp_stdio_profile_denied"

    def __init__(self, profile_name: str) -> None:
        super().__init__(
            f"MCP stdio is permitted only for runtime profile '{PROFILE_CLIENT_LOCAL}' "
            f"(active profile: '{profile_name}')"
        )
        self.profile_name = profile_name


def enforce_mcp_stdio_admission(
    *,
    server_name: str | None = None,
    server_config: Mapping[str, Any] | None = None,
) -> None:
    """Allow package stdio only locally, or for one exact reviewed host backend."""
    active_profile = get_active_capability_profile()
    if active_profile.name == PROFILE_CLIENT_LOCAL:
        return
    if active_profile.name == PROFILE_SERVER:
        admission = _INTERNAL_STDIO_ADMISSION.get()
        if (
            admission is not None
            and admission.owner == _INTERNAL_OWNER_WINDOWS_COMPUTER_USE
            and isinstance(server_name, str)
            and isinstance(server_config, Mapping)
            and admission.server_name == server_name
            and admission.server_config_fingerprint == _server_config_fingerprint(server_config)
        ):
            return
    raise MCPAdmissionError(active_profile.name)


@contextmanager
def internal_windows_computer_use_stdio_admission(
    *,
    server_name: str,
    server_config: Mapping[str, Any],
) -> Iterator[None]:
    """Bind the exact pinned CUA stdio backend to the current async call context."""
    if not isinstance(server_name, str) or not server_name.strip():
        raise ValueError("server_name must be a non-empty string")
    admission = _InternalStdioAdmission(
        owner=_INTERNAL_OWNER_WINDOWS_COMPUTER_USE,
        server_name=server_name,
        server_config_fingerprint=_server_config_fingerprint(server_config),
    )
    token = _INTERNAL_STDIO_ADMISSION.set(admission)
    try:
        yield
    finally:
        _INTERNAL_STDIO_ADMISSION.reset(token)


def _server_config_fingerprint(server_config: Mapping[str, Any]) -> str:
    if not isinstance(server_config, Mapping):
        raise ValueError("server_config must be an object")
    try:
        return json.dumps(
            dict(server_config),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("server_config must contain finite JSON values") from exc


__all__ = ["MCPAdmissionError", "enforce_mcp_stdio_admission"]
