"""Bounded interactive-auth subprocess lifecycle helpers."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

INTERACTIVE_AUTH_TIMEOUT_SECONDS = 120.0
INTERACTIVE_AUTH_TERMINATE_GRACE_SECONDS = 5.0
INTERACTIVE_AUTH_OUTPUT_MAX_BYTES = 16_384


def positive_bounded_number(value: Any, *, default: float, maximum: float) -> float:
    try:
        normalized = float(value)
    except (TypeError, ValueError):
        return default
    if normalized <= 0:
        return default
    return min(normalized, maximum)


async def read_interactive_auth_stream(stream: Any, *, max_bytes: int) -> tuple[bytes, bool]:
    """Drain a subprocess stream while retaining only a bounded diagnostic prefix."""
    if stream is None:
        return b"", False

    retained = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        remaining = max(0, max_bytes - len(retained))
        if remaining:
            retained.extend(chunk[:remaining])
        if len(chunk) > remaining:
            truncated = True
    return bytes(retained), truncated


async def run_interactive_auth_process(
    command_spec: dict[str, Any],
    *,
    connector_id: str,
    resolve_env_value: Callable[[Any], Awaitable[Any]],
) -> None:
    command = command_spec.get("command")
    args = command_spec.get("args", [])
    if not command:
        logger.warning("Interactive auth command missing for connector '%s'", connector_id)
        return

    # This is a separate executable, not the approved MCP server launch. Never
    # borrow that server's consent for an unreviewed login helper.
    from kait_os_main.core.mcp import enforce_mcp_stdio_admission
    enforce_mcp_stdio_admission()

    full_env = os.environ.copy()
    for env_key, env_value in (command_spec.get("env") or {}).items():
        resolved = await resolve_env_value(env_value) if isinstance(env_value, str) else env_value
        if resolved is not None:
            full_env[env_key] = str(resolved)

    timeout_seconds = positive_bounded_number(
        command_spec.get("timeout_seconds"), default=INTERACTIVE_AUTH_TIMEOUT_SECONDS, maximum=600.0
    )
    terminate_grace_seconds = positive_bounded_number(
        command_spec.get("terminate_grace_seconds"),
        default=INTERACTIVE_AUTH_TERMINATE_GRACE_SECONDS,
        maximum=30.0,
    )
    output_max_bytes = int(
        positive_bounded_number(
            command_spec.get("output_max_bytes"), default=float(INTERACTIVE_AUTH_OUTPUT_MAX_BYTES), maximum=65_536.0
        )
    )
    logger.info(
        "Running interactive auth for '%s' command=%s args=%s timeout_seconds=%s",
        connector_id,
        Path(str(command)).name,
        len(args),
        timeout_seconds,
    )

    process = await asyncio.create_subprocess_exec(
        str(command),
        *map(str, args),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=full_env,
    )
    stdout_task = asyncio.create_task(read_interactive_auth_stream(process.stdout, max_bytes=output_max_bytes))
    stderr_task = asyncio.create_task(read_interactive_auth_stream(process.stderr, max_bytes=output_max_bytes))

    timed_out = False
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
    except TimeoutError:
        timed_out = True
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=terminate_grace_seconds)
        except TimeoutError:
            process.kill()
            await process.wait()
    finally:
        stdout_bytes, stdout_truncated = await stdout_task
        stderr_bytes, stderr_truncated = await stderr_task

    logger.debug(
        "Interactive auth output summary connector=%s stdout_bytes=%s stderr_bytes=%s truncated=%s",
        connector_id,
        len(stdout_bytes),
        len(stderr_bytes),
        stdout_truncated or stderr_truncated,
    )
    if timed_out:
        raise RuntimeError(f"Interactive auth timed out for '{connector_id}' after {timeout_seconds:g}s")
    if process.returncode != 0:
        raise RuntimeError(f"Interactive auth failed for '{connector_id}' with exit code {process.returncode}")

    logger.info("Interactive auth for '%s' completed", connector_id)
