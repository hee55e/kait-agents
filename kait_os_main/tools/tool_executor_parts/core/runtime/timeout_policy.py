"""Tool execution timeout policy and child-task lifecycle."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

logger = logging.getLogger(__name__)


def normalize_timeout_seconds(value: object, *, default: float | None) -> float | None:
    raw_value = default if value in (None, "") else value
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return None
    return max(0.001, parsed)


def resolve_tool_timeout_seconds(
    manual: Mapping[str, object] | None,
    *,
    executor_timeout: object,
) -> float | None:
    raw_metadata = manual.get("metadata") if isinstance(manual, Mapping) else None
    metadata = raw_metadata if isinstance(raw_metadata, Mapping) else {}
    configured_timeout: object = None
    for key in ("tool_timeout_seconds", "execution_timeout_seconds", "handler_timeout_seconds"):
        if key in metadata:
            configured_timeout = metadata.get(key)
            break
    return normalize_timeout_seconds(
        configured_timeout,
        default=normalize_timeout_seconds(executor_timeout, default=None),
    )


def format_timeout_seconds(timeout_seconds: float) -> int | float:
    if float(timeout_seconds).is_integer():
        return int(timeout_seconds)
    return round(float(timeout_seconds), 3)


def build_tool_timeout_payload(
    *,
    tool_name: str,
    timeout_seconds: float,
    phase: str,
    cancellation_requested: bool,
) -> dict[str, object]:
    timeout_value = format_timeout_seconds(timeout_seconds)
    return {
        "success": False,
        "ok": False,
        "status": "error",
        "error_code": "tool_timeout",
        "error": f"Tool '{tool_name}' timed out after {timeout_value}s during {phase}.",
        "error_message": f"Tool '{tool_name}' timed out after {timeout_value}s during {phase}.",
        "tool_name": tool_name,
        "timeout_seconds": timeout_value,
        "phase": phase,
        "cancellation_requested": bool(cancellation_requested),
        "meta": {
            "timeout": True,
            "timeout_seconds": timeout_value,
            "phase": phase,
            "cancellation_requested": bool(cancellation_requested),
        },
    }


async def join_timed_out_tool_task(task: asyncio.Task[object], *, tool_name: str) -> None:
    """Wait for cancellation finality without swallowing cancellation of the caller."""

    current_task = asyncio.current_task()
    cancelling_before_join = current_task.cancelling() if current_task else 0
    try:
        await task
    except asyncio.CancelledError:
        if current_task and current_task.cancelling() > cancelling_before_join:
            raise
    except Exception as exc:
        logger.warning(
            "[ToolExecutor] cancelled tool task terminated with exception tool=%s error=%s",
            tool_name,
            exc,
            exc_info=True,
        )
    if current_task and current_task.cancelling() > cancelling_before_join:
        raise asyncio.CancelledError


async def run_tool_operation_with_timeout(
    operation: Callable[[], Awaitable[object]],
    *,
    manual: Mapping[str, object] | None,
    executor_timeout: object,
    tool_name: str,
    phase: str,
) -> object:
    timeout_seconds = resolve_tool_timeout_seconds(
        manual,
        executor_timeout=executor_timeout,
    )
    if timeout_seconds is None:
        return await operation()

    task = asyncio.create_task(operation(), name=f"tool-execution:{tool_name}")
    try:
        done, _pending = await asyncio.wait({task}, timeout=timeout_seconds)
        if task in done:
            return await task

        cancellation_requested = task.cancel()
        await join_timed_out_tool_task(task, tool_name=tool_name)
    except asyncio.CancelledError:
        if not task.done():
            task.cancel()
        # The caller owns this child until terminality, including during cleanup.
        # Waiting without forwarding repeated cancellation keeps lock/DB scopes alive.
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                continue
        await join_timed_out_tool_task(task, tool_name=tool_name)
        raise
    logger.warning(
        "[ToolExecutor] tool execution timed out tool=%s timeout_seconds=%s phase=%s cancellation_requested=%s",
        tool_name,
        format_timeout_seconds(timeout_seconds),
        phase,
        cancellation_requested,
    )
    return build_tool_timeout_payload(
        tool_name=tool_name,
        timeout_seconds=timeout_seconds,
        phase=phase,
        cancellation_requested=cancellation_requested,
    )


class ToolTimeoutPolicyMixin:
    timeout_seconds: object

    def _resolve_tool_timeout_seconds(self, manual: Mapping[str, object] | None) -> float | None:
        return resolve_tool_timeout_seconds(manual, executor_timeout=self.timeout_seconds)

    async def _run_with_tool_timeout(
        self,
        operation: Callable[[], Awaitable[object]],
        *,
        manual: Mapping[str, object] | None,
        tool_name: str,
        phase: str,
    ) -> object:
        return await run_tool_operation_with_timeout(
            operation,
            manual=manual,
            executor_timeout=self.timeout_seconds,
            tool_name=tool_name,
            phase=phase,
        )
