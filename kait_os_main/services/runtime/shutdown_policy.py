from __future__ import annotations

import asyncio
import os

from .asyncio_executor_shutdown_guard import (
    install_asyncio_executor_shutdown_guard,
    normalize_shutdown_timeout,
)
from kait_os_main.core.common.env_flags import is_truthy_env_value

_ENV_BOUNDED_EXECUTOR_SHUTDOWN = "KAIT_BOUNDED_ASYNCIO_EXECUTOR_SHUTDOWN"
_ENV_EXECUTOR_SHUTDOWN_TIMEOUT = "KAIT_ASYNCIO_EXECUTOR_SHUTDOWN_TIMEOUT"
_ENV_SERVER_GRACEFUL_TIMEOUT = "KAIT_SERVER_GRACEFUL_SHUTDOWN_TIMEOUT"
_ENV_LIFESPAN_STEP_TIMEOUT = "KAIT_LIFESPAN_SHUTDOWN_STEP_TIMEOUT"
_ENV_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT = "KAIT_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT"
_ENV_INPROCESS_CANCEL_TIMEOUT = "KAIT_INPROCESS_TASK_CANCEL_TIMEOUT"

_DEFAULT_SERVER_GRACEFUL_TIMEOUT = 5
_DEFAULT_LIFESPAN_STEP_TIMEOUT = 1.0
_DEFAULT_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT = 3.0
_DEFAULT_INPROCESS_CANCEL_TIMEOUT = 1.0

_MAX_SERVER_GRACEFUL_TIMEOUT = 30
_MAX_LIFESPAN_STEP_TIMEOUT = 10.0
_MAX_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT = 30.0
_MAX_INPROCESS_CANCEL_TIMEOUT = 30.0


def _parse_float_env(raw: str | None, default: float, max_value: float) -> float:
    if raw is None:
        return default
    try:
        candidate = float(raw)
    except Exception:
        return default
    if candidate <= 0:
        return default
    return min(candidate, max_value)


def _parse_int_env(raw: str | None, default: int, max_value: int) -> int:
    if raw is None:
        return default
    try:
        candidate = int(raw)
    except Exception:
        return default
    if candidate <= 0:
        return default
    return min(candidate, max_value)


def is_bounded_asyncio_executor_shutdown_enabled() -> bool:
    return is_truthy_env_value(os.getenv(_ENV_BOUNDED_EXECUTOR_SHUTDOWN), default="true")


def resolve_asyncio_executor_shutdown_timeout() -> float:
    return normalize_shutdown_timeout(
        _parse_float_env(
            os.getenv(_ENV_EXECUTOR_SHUTDOWN_TIMEOUT),
            default=2.0,
            max_value=30.0,
        )
    )


def install_bounded_asyncio_executor_shutdown_guard(
    *,
    loop: asyncio.AbstractEventLoop,
    force: bool = False,
) -> bool:
    if not force and not is_bounded_asyncio_executor_shutdown_enabled():
        return False
    return install_asyncio_executor_shutdown_guard(
        loop=loop,
        timeout=resolve_asyncio_executor_shutdown_timeout(),
    )


def resolve_server_graceful_shutdown_timeout(reload_enabled: bool) -> int:
    if reload_enabled:
        return 1
    return _parse_int_env(
        os.getenv(_ENV_SERVER_GRACEFUL_TIMEOUT),
        default=_DEFAULT_SERVER_GRACEFUL_TIMEOUT,
        max_value=_MAX_SERVER_GRACEFUL_TIMEOUT,
    )


def resolve_lifespan_shutdown_step_timeout() -> float:
    return _parse_float_env(
        os.getenv(_ENV_LIFESPAN_STEP_TIMEOUT),
        default=_DEFAULT_LIFESPAN_STEP_TIMEOUT,
        max_value=_MAX_LIFESPAN_STEP_TIMEOUT,
    )


def resolve_shutdown_interrupt_drain_timeout() -> float:
    return _parse_float_env(
        os.getenv(_ENV_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT),
        default=_DEFAULT_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT,
        max_value=_MAX_SHUTDOWN_INTERRUPT_DRAIN_TIMEOUT,
    )


def resolve_inprocess_task_cancel_timeout() -> float:
    return _parse_float_env(
        os.getenv(_ENV_INPROCESS_CANCEL_TIMEOUT),
        default=_DEFAULT_INPROCESS_CANCEL_TIMEOUT,
        max_value=_MAX_INPROCESS_CANCEL_TIMEOUT,
    )


__all__ = [
    "install_bounded_asyncio_executor_shutdown_guard",
    "is_bounded_asyncio_executor_shutdown_enabled",
    "resolve_asyncio_executor_shutdown_timeout",
    "resolve_inprocess_task_cancel_timeout",
    "resolve_lifespan_shutdown_step_timeout",
    "resolve_server_graceful_shutdown_timeout",
    "resolve_shutdown_interrupt_drain_timeout",
]
