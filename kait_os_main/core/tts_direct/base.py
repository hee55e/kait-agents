"""Text-to-Speech provider base interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any


class BaseTTSProvider(ABC):
    """Abstract TTS provider interface."""

    @abstractmethod
    async def synthesize_stream(self, text: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Yield synthesized audio data chunks for the given text."""

        raise NotImplementedError

    async def synthesize(self, text: str, **kwargs: Any) -> bytes:
        """Helper to collect the entire audio payload in memory."""

        data = bytearray()
        async for chunk in self.synthesize_stream(text, **kwargs):
            data.extend(chunk)
        return bytes(data)
