"""Bounded Redis readiness probe for external runtime launchers.

This probe deliberately checks ``PING`` through the same host URL used by KAIT
workers.  A listening socket or a container-local health check is not enough
to prove that a Windows host process can establish an authenticated Redis
connection through Docker's published port.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import redis.asyncio as redis
from redis.exceptions import RedisError

DEFAULT_TIMEOUT_SECONDS = 90.0
DEFAULT_PROBE_TIMEOUT_SECONDS = 2.0
DEFAULT_RETRY_INTERVAL_SECONDS = 0.5
_SUPPORTED_SCHEMES = frozenset({"redis", "rediss"})


@dataclass(frozen=True, slots=True)
class RedisReadinessResult:
    ready: bool
    attempts: int
    elapsed_seconds: float
    last_error_type: str | None = None


def redis_endpoint_label(redis_url: str) -> str:
    """Return a credential-free endpoint label and validate the URL shape."""

    try:
        parsed = urlsplit(redis_url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("REDIS_URL is malformed") from exc

    scheme = parsed.scheme.lower()
    if scheme not in _SUPPORTED_SCHEMES or not parsed.hostname:
        raise ValueError("REDIS_URL must use redis:// or rediss:// with a host")

    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    resolved_port = port or 6379
    database = parsed.path.removeprefix("/") or "0"
    safe_database = database if database.isascii() and database.isdecimal() else "?"
    return f"{scheme}://{host}:{resolved_port}/{safe_database}"


def _positive_finite(value: float, *, name: str) -> float:
    normalized = float(value)
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return normalized


async def wait_for_redis_ready(
    redis_url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    probe_timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    retry_interval_seconds: float = DEFAULT_RETRY_INTERVAL_SECONDS,
    client_factory: Callable[..., Any] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> RedisReadinessResult:
    """Retry Redis PING until ready or the bounded deadline expires."""

    redis_endpoint_label(redis_url)
    timeout = _positive_finite(timeout_seconds, name="timeout_seconds")
    probe_timeout = _positive_finite(probe_timeout_seconds, name="probe_timeout_seconds")
    retry_interval = _positive_finite(retry_interval_seconds, name="retry_interval_seconds")
    factory = client_factory or redis.Redis.from_url

    started_at = monotonic()
    deadline = started_at + timeout
    attempts = 0
    last_error_type: str | None = None

    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return RedisReadinessResult(
                ready=False,
                attempts=attempts,
                elapsed_seconds=max(0.0, monotonic() - started_at),
                last_error_type=last_error_type,
            )

        attempts += 1
        attempt_timeout = min(probe_timeout, remaining)
        client = None
        try:
            client = factory(
                redis_url,
                socket_connect_timeout=attempt_timeout,
                socket_timeout=attempt_timeout,
            )
            pong = await asyncio.wait_for(client.ping(), timeout=attempt_timeout)
            if bool(pong):
                return RedisReadinessResult(
                    ready=True,
                    attempts=attempts,
                    elapsed_seconds=max(0.0, monotonic() - started_at),
                )
            last_error_type = "UnexpectedPingResponse"
        except Exception as exc:
            last_error_type = type(exc).__name__
        finally:
            if client is not None:
                try:
                    await client.aclose()
                except (RedisError, OSError, TimeoutError):
                    pass

        remaining = deadline - monotonic()
        if remaining <= 0:
            continue
        await sleep(min(retry_interval, remaining))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Wait for the configured Redis endpoint to answer PING.")
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--probe-timeout-seconds", type=float, default=DEFAULT_PROBE_TIMEOUT_SECONDS)
    parser.add_argument("--retry-interval-seconds", type=float, default=DEFAULT_RETRY_INTERVAL_SECONDS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    redis_url = str(os.getenv("REDIS_URL") or "").strip()
    if not redis_url:
        print("Redis readiness failed: REDIS_URL is not configured.", file=sys.stderr)
        return 2

    try:
        endpoint = redis_endpoint_label(redis_url)
        result = asyncio.run(
            wait_for_redis_ready(
                redis_url,
                timeout_seconds=args.timeout_seconds,
                probe_timeout_seconds=args.probe_timeout_seconds,
                retry_interval_seconds=args.retry_interval_seconds,
            )
        )
    except ValueError as exc:
        print(f"Redis readiness configuration error: {exc}", file=sys.stderr)
        return 2

    if result.ready:
        print(
            f"Redis ready: {endpoint} (attempts={result.attempts}, "
            f"elapsed={result.elapsed_seconds:.2f}s)"
        )
        return 0

    last_error = result.last_error_type or "unknown"
    print(
        f"Redis readiness timed out for {endpoint} after {result.elapsed_seconds:.2f}s "
        f"(attempts={result.attempts}, last_error={last_error}).",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
