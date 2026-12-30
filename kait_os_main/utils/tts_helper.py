"""
TTS (Text-to-Speech) Streaming Helper Module

Provides a centralized, type-safe way to create TTS audio chunks with embedded text.
Enables accurate playback tracking for interrupt handling.

Protocol:
    [4 bytes: total_length][2 bytes: text_length][text_bytes (UTF-8)][audio_bytes]

    - total_length: 2 + text_length + audio_length (big-endian)
    - text_length: length of UTF-8 encoded text (big-endian)
    - text_bytes: the sentence text in UTF-8
    - audio_bytes: raw audio data
"""

import json
from typing import Any


class TTSChunkHelper:
    """Helper class for creating and parsing TTS audio chunks with text metadata."""

    @staticmethod
    def create_chunk(sentence: str, audio_bytes: bytes, metadata: dict[str, Any] | None = None) -> bytes:
        """
        Create a TTS chunk with embedded sentence text.

        Args:
            sentence: The text that was synthesized to audio
            audio_bytes: Raw audio data
            metadata: Optional segment metadata (v2 envelope)

        Returns:
            Binary chunk in format: [4B total_len][2B text_len][text][audio]
        """
        payload_text = sentence
        if metadata:
            envelope = {"text": sentence, **metadata}
            payload_text = json.dumps(envelope, ensure_ascii=False)

        text_bytes = payload_text.encode("utf-8")
        text_len = len(text_bytes)
        total_len = 2 + text_len + len(audio_bytes)

        return total_len.to_bytes(4, "big") + text_len.to_bytes(2, "big") + text_bytes + audio_bytes

    @staticmethod
    def parse_chunk(data: bytes) -> tuple[str, bytes]:
        """
        Parse a TTS chunk to extract sentence and audio.

        Args:
            data: Binary chunk (without the 4-byte length prefix)

        Returns:
            Tuple of (sentence_text, audio_bytes)
        """
        text_len = int.from_bytes(data[0:2], "big")
        raw_text = data[2 : 2 + text_len].decode("utf-8")
        audio_bytes = data[2 + text_len :]
        sentence = raw_text
        if raw_text.startswith("{"):
            try:
                parsed = json.loads(raw_text)
                sentence = str(parsed.get("text", raw_text))
            except (json.JSONDecodeError, TypeError):
                pass
        return sentence, audio_bytes

    @staticmethod
    def parse_chunk_with_metadata(data: bytes) -> tuple[str, bytes, dict[str, Any]]:
        """
        Parse chunk and return optional metadata (v2 envelope).
        """
        text_len = int.from_bytes(data[0:2], "big")
        raw_text = data[2 : 2 + text_len].decode("utf-8")
        audio_bytes = data[2 + text_len :]

        metadata: dict[str, Any] = {}
        sentence = raw_text
        if raw_text.startswith("{"):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    sentence = str(parsed.get("text", raw_text))
                    metadata = {k: v for k, v in parsed.items() if k != "text"}
            except (json.JSONDecodeError, TypeError):
                pass

        return sentence, audio_bytes, metadata


# Convenience instance
tts_chunk = TTSChunkHelper()
