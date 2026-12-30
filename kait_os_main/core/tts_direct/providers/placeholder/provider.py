"""Placeholder TTS provider that emits a simple WAV tone."""

from __future__ import annotations

import asyncio
import io
import math
from collections.abc import AsyncIterator

from kait_os_main.core.tts_direct.base import BaseTTSProvider


class PlaceholderProvider(BaseTTSProvider):
    """Minimal offline placeholder that generates a WAV tone."""

    def __init__(self, sample_rate: int = 16000) -> None:
        self.sample_rate = sample_rate

    def _generate_wav_bytes(self, text: str) -> bytes:
        words = max(1, len((text or "").split()))
        duration_sec = max(0.8, min(6.0, words * 0.25))

        num_samples = int(self.sample_rate * duration_sec)
        frequency = 440.0
        amplitude = 0.25

        pcm = bytearray()
        for n in range(num_samples):
            t = n / max(1, num_samples - 1)
            envelope = math.sin(math.pi * min(t, 1.0))
            sample = int(32767 * amplitude * envelope * math.sin(2 * math.pi * frequency * (n / self.sample_rate)))
            pcm += sample.to_bytes(2, byteorder="little", signed=True)

        byte_rate = self.sample_rate * 2
        block_align = 2
        subchunk2_size = len(pcm)
        chunk_size = 36 + subchunk2_size

        with io.BytesIO() as buffer:
            buffer.write(b"RIFF")
            buffer.write(chunk_size.to_bytes(4, "little"))
            buffer.write(b"WAVE")

            buffer.write(b"fmt ")
            buffer.write((16).to_bytes(4, "little"))
            buffer.write((1).to_bytes(2, "little"))
            buffer.write((1).to_bytes(2, "little"))
            buffer.write(self.sample_rate.to_bytes(4, "little"))
            buffer.write(byte_rate.to_bytes(4, "little"))
            buffer.write(block_align.to_bytes(2, "little"))
            buffer.write((16).to_bytes(2, "little"))

            buffer.write(b"data")
            buffer.write(subchunk2_size.to_bytes(4, "little"))
            buffer.write(pcm)

            return buffer.getvalue()

    async def synthesize_stream(self, text: str, **kwargs) -> AsyncIterator[bytes]:
        chunk_size = int(kwargs.get("chunk_size", 16 * 1024))
        payload = self._generate_wav_bytes(text or "")

        for index in range(0, len(payload), chunk_size):
            yield payload[index : index + chunk_size]
            await asyncio.sleep(0)
