"""Provider-level concurrency gates for OpenAI-compatible invocation paths."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
import time
import uuid
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

from kait_os_main.core.common.observability import (
    emit_execution_trace,
    record_latency_probe,
    resolve_latency_threshold_ms,
)

from .provider_runtime_config import (
    canonicalize_provider_name,
    normalize_provider_name,
    provider_config_scopes,
)

logger = logging.getLogger(__name__)

_PROVIDER_CONCURRENCY_UNLIMITED = 0
_LIMITER_LOCK = threading.Lock()
_LIMITERS_BY_LOOP: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, "_ProviderLimiter"]] = weakref.WeakKeyDictionary()


@dataclass(slots=True)
class ProviderConcurrencyLease:
    lease_id: str
    provider: str
    operation: str
    key: str
    limit: int
    queue_wait_seconds: float
    active_before: int
    pending_before: int
    active_after: int

    @property
    def waited(self) -> bool:
        return self.queue_wait_seconds > 0.0005 or self.pending_before > 0 or self.active_before >= self.limit

    def to_metadata(self) -> dict[str, Any]:
        queue_wait_ms = round(self.queue_wait_seconds * 1000, 3)
        return {
            "lease_id": self.lease_id,
            "provider": self.provider,
            "operation": self.operation,
            "key": self.key,
            "limit": self.limit,
            "queue_wait_seconds": round(self.queue_wait_seconds, 4),
            "provider_queue_wait_ms": queue_wait_ms,
            "active_before": self.active_before,
            "pending_before": self.pending_before,
            "active_after": self.active_after,
        }


@dataclass(slots=True)
class _ProviderLimiter:
    condition: asyncio.Condition
    limit: int
    active: int = 0
    pending: int = 0


_canonicalize_provider_name = canonicalize_provider_name
_normalize_provider_name = normalize_provider_name


def _nested_config_values(provider: Any) -> list[dict[str, Any]]:
    return provider_config_scopes(provider, sections=("concurrency",))


def _coerce_limit(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(_PROVIDER_CONCURRENCY_UNLIMITED, parsed)


def _first_config_limit(provider: Any, operation: str) -> int | None:
    operation_keys = (
        ("max_concurrent_streams", "stream_concurrency_limit")
        if operation == "stream"
        else ("max_concurrent_invocations", "invoke_concurrency_limit")
    )
    common_keys = (
        "provider_concurrency_limit",
        "max_concurrent_provider_requests",
        "max_concurrent_requests",
    )
    for config in _nested_config_values(provider):
        for key in (*operation_keys, *common_keys):
            limit = _coerce_limit(config.get(key))
            if limit is not None:
                return limit
    return None


def _first_env_limit(provider: Any, operation: str) -> int | None:
    provider_name = _normalize_provider_name(provider).replace("-", "_").upper()
    candidates = [
        f"KAIT_LLM_{provider_name}_{operation.upper()}_MAX_CONCURRENT",
        f"KAIT_LLM_{provider_name}_MAX_CONCURRENT",
        "KAIT_LLM_PROVIDER_MAX_CONCURRENT",
    ]
    for name in candidates:
        raw = os.getenv(name)
        limit = _coerce_limit(raw)
        if limit is not None:
            return limit
    return None


def resolve_provider_concurrency_limit(provider: Any, operation: str) -> int | None:
    """Return max concurrent requests for this provider operation, or None for unlimited."""
    limit = _first_config_limit(provider, operation)
    if limit is None:
        limit = _first_env_limit(provider, operation)
    if limit is None or limit <= _PROVIDER_CONCURRENCY_UNLIMITED:
        return None
    return limit


def _short_hash(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "anonymous"
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:12]


def resolve_provider_concurrency_key(provider: Any, operation: str) -> str:
    """Resolve a non-secret, account-oriented concurrency bucket key."""
    provider_name = _normalize_provider_name(provider)
    config = getattr(provider, "config", None) if isinstance(getattr(provider, "config", None), dict) else {}
    nested = config.get("config") if isinstance(config.get("config"), dict) else {}
    scope = str(config.get("provider_concurrency_scope") or nested.get("provider_concurrency_scope") or "account").strip().lower()

    base_url = (
        getattr(provider, "base_url", None)
        or getattr(provider, "_base_url", None)
        or config.get("base_url")
        or nested.get("base_url")
        or getattr(getattr(provider, "client", None), "base_url", None)
        or "default"
    )
    account_id = None
    resolver = getattr(provider, "_resolve_account_id", None)
    if callable(resolver):
        try:
            account_id = resolver()
        except Exception:
            account_id = None
    account_id = account_id or config.get("oauth_account_id") or nested.get("oauth_account_id")

    auth_context = {}
    auth_getter = getattr(provider, "get_auth_context", None)
    if callable(auth_getter):
        try:
            auth_context = auth_getter() or {}
        except Exception:
            auth_context = {}
    auth_hash = _short_hash(auth_context.get("value") or getattr(provider, "bearer_token", None) or getattr(provider, "api_key", None))

    parts = [provider_name, operation]
    if scope == "model":
        parts.append(str(getattr(provider, "model", "default")))
    if scope in {"account", "model"}:
        parts.extend([str(base_url), str(account_id or auth_hash)])
    return "|".join(parts)


def _get_limiter(*, loop: asyncio.AbstractEventLoop, key: str, limit: int) -> _ProviderLimiter:
    with _LIMITER_LOCK:
        loop_limiters = _LIMITERS_BY_LOOP.setdefault(loop, {})
        limiter = loop_limiters.get(key)
        if limiter is None:
            limiter = _ProviderLimiter(condition=asyncio.Condition(), limit=limit)
            loop_limiters[key] = limiter
            return limiter

        if limiter.limit == limit:
            return limiter

        # Limits may be configured per provider instance while the concurrency
        # bucket is account-scoped.  Do not let a later, stricter request be
        # admitted through an older looser semaphore.  When the bucket is idle,
        # adopt the latest requested limit; while active, shrink immediately and
        # only expand after the bucket drains.
        if limiter.active == 0 and limiter.pending == 0:
            limiter = _ProviderLimiter(condition=asyncio.Condition(), limit=limit)
            loop_limiters[key] = limiter
        elif limit < limiter.limit:
            limiter.limit = limit
        return limiter


@asynccontextmanager
async def provider_concurrency_gate(provider: Any, operation: str) -> AsyncIterator[ProviderConcurrencyLease | None]:
    """Async context manager that gates provider calls without duplicating requests."""
    normalized_operation = "stream" if operation == "stream" else "invoke"
    limit = resolve_provider_concurrency_limit(provider, normalized_operation)
    if limit is None:
        yield None
        return

    loop = asyncio.get_running_loop()
    provider_name = _normalize_provider_name(provider)
    key = resolve_provider_concurrency_key(provider, normalized_operation)
    limiter = _get_limiter(loop=loop, key=key, limit=limit)
    lease_id = uuid.uuid4().hex[:12]
    started = time.perf_counter()
    async with limiter.condition:
        pending_before = limiter.pending
        active_before = limiter.active
        effective_limit = limiter.limit
        limiter.pending += 1
        emit_execution_trace(
            "provider.concurrency.wait_started",
            lease_id=lease_id,
            provider=provider_name,
            operation=normalized_operation,
            key=key,
            limit=effective_limit,
            active_before=active_before,
            pending_before=pending_before,
        )
        try:
            while limiter.active >= limiter.limit:
                await limiter.condition.wait()
            queue_wait_seconds = time.perf_counter() - started
            limiter.pending = max(0, limiter.pending - 1)
            limiter.active += 1
            effective_limit = limiter.limit
            active_after = limiter.active
            pending_after = limiter.pending
        except BaseException:
            limiter.pending = max(0, limiter.pending - 1)
            limiter.condition.notify_all()
            raise

    lease = ProviderConcurrencyLease(
        lease_id=lease_id,
        provider=provider_name,
        operation=normalized_operation,
        key=key,
        limit=effective_limit,
        queue_wait_seconds=queue_wait_seconds,
        active_before=active_before,
        pending_before=pending_before,
        active_after=active_after,
    )
    if lease.waited:
        logger.info("[ProviderConcurrency] queued provider call: %s", lease.to_metadata())
    record_latency_probe(
        logger,
        phase="provider_concurrency_gate",
        operation=normalized_operation,
        duration_ms=queue_wait_seconds * 1000,
        warning_threshold_ms=resolve_latency_threshold_ms(
            "KAIT_PROVIDER_CONCURRENCY_WAIT_WARNING_MS",
            1000.0,
        ),
        notice_threshold_ms=resolve_latency_threshold_ms(
            "KAIT_PROVIDER_CONCURRENCY_WAIT_NOTICE_MS",
            100.0,
        ),
        extra_fields={
            "lease_id": lease_id,
            "provider": provider_name,
            "key": key,
            "limit": effective_limit,
            "active_after": active_after,
            "pending_after": pending_after,
        },
    )
    emit_execution_trace(
        "provider.concurrency.acquired",
        lease_id=lease_id,
        provider=provider_name,
        operation=normalized_operation,
        key=key,
        limit=effective_limit,
        queue_wait_seconds=round(queue_wait_seconds, 4),
        provider_queue_wait_ms=round(queue_wait_seconds * 1000, 3),
        active_after=active_after,
        pending_after=pending_after,
    )
    try:
        yield lease
    finally:
        async with limiter.condition:
            limiter.active = max(0, limiter.active - 1)
            active_after_release = limiter.active
            pending_after_release = limiter.pending
            limiter.condition.notify_all()
        emit_execution_trace(
            "provider.concurrency.released",
            lease_id=lease_id,
            provider=provider_name,
            operation=normalized_operation,
            key=key,
            limit=limiter.limit,
            active_after=active_after_release,
            pending_after=pending_after_release,
        )
