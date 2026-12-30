from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID

from .contracts import AttemptUsageReceipt


@dataclass(frozen=True)
class AttemptLifecycleSnapshot:
    attempt_id: UUID
    transport_started: bool
    partial_usage: AttemptUsageReceipt | None
    terminal_usage: AttemptUsageReceipt | None

    @property
    def best_usage(self) -> AttemptUsageReceipt | None:
        return self.terminal_usage or self.partial_usage


class AttemptLifecycleRecorder:
    """Attempt-local, DB-free handoff between response modes and cost settlement."""

    def __init__(
        self,
        *,
        attempt_id: UUID,
        on_transport_start: Callable[[UUID], Awaitable[None]],
    ) -> None:
        self.attempt_id = attempt_id
        self._on_transport_start = on_transport_start
        self._transport_started = False
        self._partial_usage: AttemptUsageReceipt | None = None
        self._terminal_usage: AttemptUsageReceipt | None = None
        self._start_lock = asyncio.Lock()

    async def mark_transport_started(self) -> None:
        if self._transport_started:
            return
        async with self._start_lock:
            if self._transport_started:
                return
            await self._on_transport_start(self.attempt_id)
            self._transport_started = True

    def observe_partial_usage(self, receipt: AttemptUsageReceipt) -> None:
        if self._terminal_usage is not None:
            return
        self._partial_usage = receipt

    def seal_terminal_usage(self, receipt: AttemptUsageReceipt) -> None:
        if self._terminal_usage is None:
            self._terminal_usage = receipt

    def snapshot(self) -> AttemptLifecycleSnapshot:
        return AttemptLifecycleSnapshot(
            attempt_id=self.attempt_id,
            transport_started=self._transport_started,
            partial_usage=self._partial_usage,
            terminal_usage=self._terminal_usage,
        )


__all__ = ["AttemptLifecycleRecorder", "AttemptLifecycleSnapshot"]
