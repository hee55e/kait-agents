from __future__ import annotations

import asyncio
import inspect
import threading
import types
import warnings
import weakref

from kait_os_main.utils.logger import get_logger

logger = get_logger("asyncio_shutdown_guard")

_ORIGINAL_SHUTDOWN_DEFAULT_EXECUTOR = asyncio.BaseEventLoop.shutdown_default_executor
_SUPPORTS_TIMEOUT_PARAM = "timeout" in inspect.signature(_ORIGINAL_SHUTDOWN_DEFAULT_EXECUTOR).parameters
_INSTALL_LOCK = threading.Lock()
_INSTALLED_LOOPS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, float] = weakref.WeakKeyDictionary()

_DEFAULT_TIMEOUT = 2.0
_MAX_TIMEOUT = 30.0


def normalize_shutdown_timeout(timeout: float | None = None) -> float:
    if timeout is None:
        return _DEFAULT_TIMEOUT

    try:
        candidate = float(timeout)
    except Exception:
        candidate = _DEFAULT_TIMEOUT

    if candidate <= 0:
        return _DEFAULT_TIMEOUT
    return min(candidate, _MAX_TIMEOUT)


def _resolve_effective_timeout(
    requested_timeout: float | None,
    *,
    configured_timeout: float,
) -> float:
    if requested_timeout is None:
        return configured_timeout
    try:
        requested = float(requested_timeout)
    except Exception:
        requested = configured_timeout
    if requested <= 0:
        requested = configured_timeout
    return min(requested, configured_timeout)


async def _call_original_with_timeout(
    loop: asyncio.AbstractEventLoop,
    effective_timeout: float,
):
    if _SUPPORTS_TIMEOUT_PARAM:
        return await _ORIGINAL_SHUTDOWN_DEFAULT_EXECUTOR(loop, timeout=effective_timeout)

    # Python versions without timeout parameter: cap with asyncio.wait_for.
    return await asyncio.wait_for(_ORIGINAL_SHUTDOWN_DEFAULT_EXECUTOR(loop), timeout=effective_timeout)


async def _bounded_shutdown_default_executor(
    loop: asyncio.AbstractEventLoop,
    timeout: float | None = None,
):
    with _INSTALL_LOCK:
        configured_timeout = _INSTALLED_LOOPS.get(loop, _DEFAULT_TIMEOUT)
    effective_timeout = _resolve_effective_timeout(
        timeout,
        configured_timeout=configured_timeout,
    )
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="The executor did not finishing joining its threads within .* seconds.",
            category=RuntimeWarning,
        )
        return await _call_original_with_timeout(loop, effective_timeout)


def install_asyncio_executor_shutdown_guard(
    *,
    loop: asyncio.AbstractEventLoop,
    timeout: float | None = None,
) -> bool:
    """Install bounded executor shutdown on one explicitly owned event loop."""

    configured_timeout = normalize_shutdown_timeout(timeout)
    with _INSTALL_LOCK:
        if loop in _INSTALLED_LOOPS:
            return False
        if "shutdown_default_executor" in vars(loop):
            raise RuntimeError("Event loop already owns a shutdown_default_executor override")

        loop.shutdown_default_executor = types.MethodType(  # type: ignore[method-assign]
            _bounded_shutdown_default_executor,
            loop,
        )
        _INSTALLED_LOOPS[loop] = configured_timeout

    logger.info(
        "[AsyncioShutdownGuard] Installed loop-scoped bounded default-executor shutdown "
        "(loop=%s, timeout=%.3fs)",
        type(loop).__name__,
        configured_timeout,
    )
    return True


def uninstall_asyncio_executor_shutdown_guard(
    *,
    loop: asyncio.AbstractEventLoop,
) -> bool:
    with _INSTALL_LOCK:
        if loop not in _INSTALLED_LOOPS:
            return False
        del _INSTALLED_LOOPS[loop]
        try:
            delattr(loop, "shutdown_default_executor")
        except AttributeError:
            pass
        return True


def is_asyncio_executor_shutdown_guard_installed(
    loop: asyncio.AbstractEventLoop | None = None,
) -> bool:
    with _INSTALL_LOCK:
        if loop is None:
            return bool(_INSTALLED_LOOPS)
        return loop in _INSTALLED_LOOPS


__all__ = [
    "install_asyncio_executor_shutdown_guard",
    "is_asyncio_executor_shutdown_guard_installed",
    "normalize_shutdown_timeout",
    "uninstall_asyncio_executor_shutdown_guard",
]
