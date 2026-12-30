"""Process-scoped identity for durable execution lease ownership."""

from __future__ import annotations

import os
import socket
from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import uuid4

_PROCESS_GENERATION = str(uuid4())
_PROCESS_HOST = socket.gethostname().strip() or "unknown-host"
_PROCESS_PID = os.getpid()


@dataclass(frozen=True, slots=True)
class ExecutionProcessIdentity:
    """Stable identity shared by execution actors inside one OS process."""

    component: str
    host: str
    pid: int
    process_generation: str

    @property
    def lease_owner(self) -> str:
        return f"{self.component}:{self.host}:{self.pid}"


_CURRENT_EXECUTION_PROCESS_IDENTITY: ContextVar[ExecutionProcessIdentity | None] = ContextVar(
    "kait_current_execution_process_identity",
    default=None,
)


def get_process_generation() -> str:
    """Return the UUID generated exactly once when this process imports the owner module."""

    return _PROCESS_GENERATION


def build_execution_process_identity(*, component: str) -> ExecutionProcessIdentity:
    normalized_component = str(component or "").strip()
    if not normalized_component:
        raise ValueError("component is required")
    return ExecutionProcessIdentity(
        component=normalized_component,
        host=_PROCESS_HOST,
        pid=_PROCESS_PID,
        process_generation=_PROCESS_GENERATION,
    )


def bind_execution_process_identity(
    identity: ExecutionProcessIdentity,
) -> Token[ExecutionProcessIdentity | None]:
    """Bind the trusted runner identity for the current async execution context."""

    if not isinstance(identity, ExecutionProcessIdentity):
        raise TypeError("identity must be an ExecutionProcessIdentity")
    return _CURRENT_EXECUTION_PROCESS_IDENTITY.set(identity)


def get_bound_execution_process_identity() -> ExecutionProcessIdentity | None:
    """Return the server-owned runner identity inherited by the current task."""

    return _CURRENT_EXECUTION_PROCESS_IDENTITY.get()


def reset_execution_process_identity(
    token: Token[ExecutionProcessIdentity | None],
) -> None:
    """Restore the previous trusted runner identity binding."""

    _CURRENT_EXECUTION_PROCESS_IDENTITY.reset(token)
