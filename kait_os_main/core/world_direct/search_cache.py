"""Session-scoped singleflight cache for billed provider search payloads.

Search providers bill per call and repeat the same query within a session
(agent re-reads, parallel workers) produced different result sets. The cache
is keyed by the exact mapped provider arguments so a different option set can
never reuse another call's payload. Only the provider payload is cached;
World normalization (snippet limits, warnings) is re-applied per request.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from hashlib import sha256
import json
from time import monotonic
from typing import Any, Awaitable, Callable

_DEFAULT_TTL_SECONDS = 3600.0
_DEFAULT_ENTRIES = 64


class SearchResultCache:
    def __init__(self, *, ttl_seconds: float = _DEFAULT_TTL_SECONDS, max_entries: int = _DEFAULT_ENTRIES) -> None:
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._pending: dict[str, asyncio.Task[dict[str, Any]]] = {}

    @staticmethod
    def key(scope: tuple[str, str], engine_id: str, mapped_args: dict[str, Any]) -> str:
        material = json.dumps(
            {"scope": list(scope), "engine": engine_id, "args": mapped_args},
            sort_keys=True,
            default=str,
            ensure_ascii=False,
        )
        return sha256(material.encode("utf-8")).hexdigest()

    async def get_or_fetch(
        self,
        key: str,
        fetch: Callable[[], Awaitable[dict[str, Any]]],
    ) -> tuple[dict[str, Any], bool]:
        cached = self._entries.get(key)
        if cached is not None:
            expires_at, payload = cached
            if expires_at > monotonic():
                self._entries.move_to_end(key)
                return payload, True
            self._entries.pop(key, None)
        pending = self._pending.get(key)
        if pending is not None:
            return await asyncio.shield(pending), True
        task = asyncio.create_task(fetch())
        self._pending[key] = task
        try:
            payload = await asyncio.shield(task)
        finally:
            self._pending.pop(key, None)
        if isinstance(payload, dict):
            self._entries[key] = (monotonic() + self._ttl, payload)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return payload, False
