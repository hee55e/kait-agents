"""Mock realtime provider for contract tests and architecture bootstrap."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from ...base import (
    BaseRealtimeProvider,
    BaseRealtimeSession,
    RealtimeSessionConfig,
    RealtimeSessionEvent,
    RealtimeTranscriptEvent,
    coerce_realtime_session_config,
)


class MockRealtimeSession(BaseRealtimeSession):
    def __init__(self, config: RealtimeSessionConfig) -> None:
        self.config = config
        self._queue: asyncio.Queue[RealtimeSessionEvent | None] = asyncio.Queue()
        self._closed = False

    async def send_audio(self, audio: bytes, **kwargs: Any) -> None:
        if self._closed:
            return
        await self._queue.put(
            RealtimeSessionEvent(
                event_type="input_audio",
                metadata={"bytes": len(audio), **({"kwargs": kwargs} if kwargs else {})},
            )
        )

    async def send_text(self, text: str, **kwargs: Any) -> None:
        if self._closed:
            return
        normalized = str(text or "").strip()
        if not normalized:
            return
        await self._queue.put(
            RealtimeSessionEvent(
                event_type="transcript",
                transcript=RealtimeTranscriptEvent(role="user", text=normalized, is_final=True),
                metadata={"source": "mock", **({"kwargs": kwargs} if kwargs else {})},
            )
        )

    async def interrupt(self, *, reason: str | None = None) -> None:
        if self._closed:
            return
        await self._queue.put(
            RealtimeSessionEvent(
                event_type="interrupted",
                metadata={"reason": reason or "user"},
            )
        )

    async def commit_turn(self) -> None:
        if self._closed:
            return
        await self._queue.put(
            RealtimeSessionEvent(
                event_type="turn_committed",
                metadata={"provider": self.config.provider, "model": self.config.model},
            )
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._queue.put(None)

    def receive(self) -> AsyncIterator[RealtimeSessionEvent]:
        async def _iterator() -> AsyncIterator[RealtimeSessionEvent]:
            while True:
                item = await self._queue.get()
                if item is None:
                    break
                yield item

        return _iterator()


class MockRealtimeProvider(BaseRealtimeProvider):
    async def connect(
        self,
        config: RealtimeSessionConfig | dict[str, Any],
        **kwargs: Any,
    ) -> BaseRealtimeSession:
        session_config = coerce_realtime_session_config(config)
        if kwargs:
            session_config.metadata.update({"connect_kwargs": kwargs})
        return MockRealtimeSession(session_config)
